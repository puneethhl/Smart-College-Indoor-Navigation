"""
database/db.py — Dual SQLite & Neon PostgreSQL Connection & Query Interface
===========================================================================
Provides unified database connection management, atomic transactions,
parameterized query execution, row compatibility, and Flask CLI integration:

- Local default: SQLite (`sqlite3`, `PRAGMA foreign_keys = ON`, `WAL` mode)
- Production (when `DATABASE_URL` is configured): PostgreSQL via `psycopg` 3
  (Neon-compatible TLS, PgBouncer `prepare_threshold=None`, `? -> %s` placeholder
  translation, `RETURNING id` support for `lastrowid`, and `CompatRow` parity).
"""

from contextlib import contextmanager
import logging
from pathlib import Path
import re
import sqlite3
from typing import Any, Generator, Iterable, List, Optional, Sequence, Tuple, Union

import click
from flask import current_app, g
from flask.cli import with_appcontext

from config import normalize_database_url, redact_database_url, resolve_database_path

logger = logging.getLogger(__name__)

try:
    import psycopg  # type: ignore
    _PSYCOPG_AVAILABLE = True
    DatabaseError: Tuple[type, ...] = (sqlite3.Error, psycopg.Error)
    DatabaseIntegrityError: Tuple[type, ...] = (sqlite3.IntegrityError, psycopg.IntegrityError)
except ImportError:
    psycopg = None  # type: ignore
    _PSYCOPG_AVAILABLE = False
    DatabaseError = (sqlite3.Error,)
    DatabaseIntegrityError = (sqlite3.IntegrityError,)

# Integer-ID tables whose INSERT statements use `RETURNING id` in PostgreSQL
# to populate `lastrowid` identically to SQLite (`navigation_settings` uses TEXT PK).
_PG_IDENTITY_TABLES = frozenset({
    "buildings",
    "floors",
    "rooms",
    "facilities",
    "navigation_nodes",
    "staircases",
    "navigation_edges",
    "administrators",
    "uploaded_maps",
})

_INSERT_TABLE_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+\"?([a-zA-Z_][a-zA-Z0-9_]*)\"?\b",
    re.IGNORECASE,
)
_RETURNING_RE = re.compile(r"\bRETURNING\b", re.IGNORECASE)


class CompatRow:
    """
    Lightweight row object providing 100% `sqlite3.Row` API parity for PostgreSQL:
    supports `row['col']`, `row[0]`, `row[1:3]`, `row.keys()`, `dict(row)`,
    tuple unpacking (`a, b = row`), and `'col' in row.keys()`.
    """

    __slots__ = ("_columns", "_values", "_index_map")

    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        cols = tuple(columns)
        vals = tuple(values)
        self._columns = cols
        self._values = vals
        self._index_map = {name: idx for idx, name in enumerate(cols)}

    def keys(self) -> List[str]:
        return list(self._columns)

    def __getitem__(self, key: Union[str, int, slice]) -> Any:
        if isinstance(key, str):
            try:
                return self._values[self._index_map[key]]
            except KeyError as exc:
                raise KeyError(f"No item with that key: {key!r}") from exc
        return self._values[key]

    def __len__(self) -> int:
        return len(self._values)

    def __iter__(self):
        return iter(self._values)

    def __contains__(self, item: object) -> bool:
        return item in self._values

    def __eq__(self, other: object) -> bool:
        if isinstance(other, CompatRow):
            return self._columns == other._columns and self._values == other._values
        if isinstance(other, tuple):
            return self._values == other
        return NotImplemented

    def __repr__(self) -> str:
        pairs = ", ".join(f"{k}={v!r}" for k, v in zip(self._columns, self._values))
        return f"<CompatRow({pairs})>"


def translate_sql_for_postgres(sql: str, append_returning_id: bool = False) -> Tuple[str, bool]:
    """
    Convert SQLite `?` placeholders into PostgreSQL `%s` placeholders while
    preserving single-quoted string literals, double-quoted identifiers, and
    SQL comments, and escaping any standalone `%` characters outside quotes.

    When `append_returning_id=True` and the query is an `INSERT INTO <table>`
    for one of the 9 integer-identity tables without an existing `RETURNING`
    clause, appends `RETURNING id` and returns `(translated_sql, True)`.
    """
    out: List[str] = []
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]

        # Single-quoted SQL string literal ('...' with '' escape)
        if ch == "'":
            out.append(ch)
            i += 1
            while i < n:
                c2 = sql[i]
                out.append(c2)
                i += 1
                if c2 == "'":
                    if i < n and sql[i] == "'":
                        out.append(sql[i])
                        i += 1
                    else:
                        break
            continue

        # Double-quoted SQL identifier ("...")
        if ch == '"':
            out.append(ch)
            i += 1
            while i < n:
                c2 = sql[i]
                out.append(c2)
                i += 1
                if c2 == '"':
                    if i < n and sql[i] == '"':
                        out.append(sql[i])
                        i += 1
                    else:
                        break
            continue

        # Single-line comment (-- ...\n)
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i)
            if nl == -1:
                out.append(sql[i:])
                break
            out.append(sql[i : nl + 1])
            i = nl + 1
            continue

        # Block comment (/* ... */)
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                out.append(sql[i:])
                break
            out.append(sql[i : end + 2])
            i = end + 2
            continue

        if ch == "?":
            out.append("%s")
            i += 1
            continue

        if ch == "%":
            out.append("%%")
            i += 1
            continue

        out.append(ch)
        i += 1

    translated = "".join(out)
    added_returning = False

    if append_returning_id:
        m = _INSERT_TABLE_RE.match(translated)
        if m and m.group(1).lower() in _PG_IDENTITY_TABLES and not _RETURNING_RE.search(translated):
            stripped = translated.rstrip()
            if stripped.endswith(";"):
                stripped = stripped[:-1].rstrip()
            translated = f"{stripped} RETURNING id"
            added_returning = True

    return translated, added_returning


class PostgresCompatCursor:
    """Cursor wrapper normalizing `psycopg` results to `CompatRow` and exposing `lastrowid`."""

    def __init__(self, raw_cursor: Any, lastrowid: Optional[int] = None, prefetched_rows: Optional[List[CompatRow]] = None) -> None:
        self._cur = raw_cursor
        self.lastrowid = lastrowid
        self.rowcount: int = getattr(raw_cursor, "rowcount", -1)
        self._prefetched = prefetched_rows

    def _wrap_rows(self, raw_rows: Iterable[Sequence[Any]]) -> List[CompatRow]:
        desc = getattr(self._cur, "description", None)
        if not desc:
            return []
        cols = tuple(col.name if hasattr(col, "name") else col[0] for col in desc)
        return [r if isinstance(r, CompatRow) else CompatRow(cols, r) for r in raw_rows]

    def fetchall(self) -> List[CompatRow]:
        if self._prefetched is not None:
            rows, self._prefetched = self._prefetched, []
            return rows
        if not getattr(self._cur, "description", None):
            return []
        return self._wrap_rows(self._cur.fetchall())

    def fetchone(self) -> Optional[CompatRow]:
        if self._prefetched is not None:
            if not self._prefetched:
                return None
            return self._prefetched.pop(0)
        if not getattr(self._cur, "description", None):
            return None
        row = self._cur.fetchone()
        if row is None:
            return None
        desc = self._cur.description
        cols = tuple(col.name if hasattr(col, "name") else col[0] for col in desc)
        return row if isinstance(row, CompatRow) else CompatRow(cols, row)

    def close(self) -> None:
        try:
            self._cur.close()
        except Exception:
            pass


class PostgresCompatConnection:
    """
    Connection adapter around `psycopg.Connection` providing the exact interface
    used across the application (`execute`, `executemany`, `commit`, `rollback`,
    `close`, and `with conn:` atomic context management).
    """

    backend = "postgres"

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    @property
    def raw_connection(self) -> Any:
        return self._conn

    def execute(
        self,
        query: str,
        args: Sequence[Any] = (),
        *,
        returning_id: bool = False,
    ) -> PostgresCompatCursor:
        pg_sql, added_returning = translate_sql_for_postgres(query, append_returning_id=returning_id)
        cur = self._conn.cursor()
        params = tuple(args) if args else None
        if params:
            cur.execute(pg_sql, params)
        else:
            cur.execute(pg_sql)

        last_id: Optional[int] = None
        if added_returning and getattr(cur, "description", None):
            ret_row = cur.fetchone()
            if ret_row is not None:
                last_id = int(ret_row[0])
            return PostgresCompatCursor(cur, lastrowid=last_id, prefetched_rows=[])

        return PostgresCompatCursor(cur, lastrowid=last_id)

    def executemany(
        self,
        query: str,
        seq_of_args: Sequence[Sequence[Any]],
    ) -> PostgresCompatCursor:
        pg_sql, _ = translate_sql_for_postgres(query, append_returning_id=False)
        cur = self._conn.cursor()
        cur.executemany(pg_sql, [tuple(a) for a in seq_of_args])
        return PostgresCompatCursor(cur, lastrowid=None)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "PostgresCompatConnection":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


DbConnection = Union[sqlite3.Connection, PostgresCompatConnection]


def is_postgres_connection(conn: Any) -> bool:
    """Return True if `conn` is a PostgreSQL connection wrapper."""
    return getattr(conn, "backend", "sqlite") == "postgres"


def _is_postgres_url(target: Union[str, Path, None]) -> bool:
    if not isinstance(target, str):
        return False
    lowered = target.strip().lower()
    return lowered.startswith("postgresql://") or lowered.startswith("postgres://")


def _create_postgres_connection(database_url: str) -> PostgresCompatConnection:
    """
    Establish a Psycopg 3 connection to PostgreSQL / Neon with `prepare_threshold=None`
    for PgBouncer transaction-pooler safety and a 10-second connect timeout.
    """
    if not _PSYCOPG_AVAILABLE or psycopg is None:
        raise RuntimeError(
            "PostgreSQL DATABASE_URL is configured, but 'psycopg' is not installed. "
            "Install it with: pip install 'psycopg[binary]>=3.2,<4.0'"
        )
    normalized_url = normalize_database_url(database_url)
    try:
        raw_conn = psycopg.connect(
            normalized_url,
            autocommit=False,
            connect_timeout=10,
            prepare_threshold=None,
        )
        return PostgresCompatConnection(raw_conn)
    except Exception as exc:
        logger.critical(
            "Failed to connect to PostgreSQL database (%s): %s",
            redact_database_url(normalized_url),
            exc.__class__.__name__,
        )
        raise


def _create_sqlite_connection(path: Union[str, Path]) -> sqlite3.Connection:
    """
    Establish a configured SQLite connection with `PRAGMA foreign_keys = ON`,
    `WAL` journal mode, and `sqlite3.Row` factory.
    """
    path_obj = Path(path).resolve()
    path_obj.parent.mkdir(parents=True, exist_ok=True)

    try:
        conn = sqlite3.connect(
            str(path_obj),
            timeout=15.0,
            check_same_thread=False,
        )
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error as exc:
        logger.critical("Failed to connect to SQLite database at %s: %s", path_obj, exc)
        raise


def _create_connection(target: Union[str, Path]) -> DbConnection:
    """Create either a PostgreSQL or SQLite connection depending on `target`."""
    if _is_postgres_url(target):
        return _create_postgres_connection(str(target))
    return _create_sqlite_connection(target)


def get_db(db_path: Optional[Union[str, Path]] = None) -> DbConnection:
    """
    Retrieve or create the active database connection (PostgreSQL in production
    when `DATABASE_URL` is configured; SQLite locally and in isolated test fixtures).

    Parameters
    ----------
    db_path : Optional[Union[str, Path]]
        Explicit SQLite file path or PostgreSQL URL override.
    """
    if db_path is not None:
        if current_app:
            if "db" not in g:
                g.db = _create_connection(db_path)
            return g.db
        return _create_connection(db_path)

    if current_app:
        if "db" not in g:
            cfg_url = normalize_database_url(current_app.config.get("DATABASE_URL"))
            # If a test explicitly overrides app.config["DATABASE_PATH"] without setting
            # a custom app.config["DATABASE_URL"], honor the isolated SQLite test DB.
            cfg_backend = current_app.config.get("DB_BACKEND", "postgres" if cfg_url else "sqlite")
            default_db_path = current_app.config.get("_INITIAL_DATABASE_PATH")
            cur_db_path = current_app.config.get("DATABASE_PATH")
            sqlite_overridden = (
                default_db_path is not None
                and cur_db_path is not None
                and Path(cur_db_path) != Path(default_db_path)
            )
            if cfg_url and cfg_backend == "postgres" and not sqlite_overridden:
                g.db = _create_postgres_connection(cfg_url)
            else:
                target_sqlite = cur_db_path or resolve_database_path()
                g.db = _create_sqlite_connection(target_sqlite)
        return g.db

    import os
    env_url = normalize_database_url(os.getenv("DATABASE_URL"))
    if env_url:
        return _create_postgres_connection(env_url)
    return _create_sqlite_connection(resolve_database_path())


def close_db(error: Optional[BaseException] = None) -> None:
    """Close the active database connection at the end of the Flask request lifecycle."""
    db = g.pop("db", None) if "db" in g else None
    if db is not None:
        db.close()
        logger.debug("Database connection closed for request context.")


@contextmanager
def transaction(db: Optional[DbConnection] = None) -> Generator[DbConnection, None, None]:
    """
    Atomic transaction context manager for both SQLite and PostgreSQL.
    Commits on normal exit and rolls back on any raised exception.
    """
    conn = db or get_db()
    try:
        yield conn
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except DatabaseError as rb_err:
            logger.warning("Rollback error during transaction recovery: %s", rb_err)
        logger.error("Transaction rolled back due to error: %s", exc)
        raise


def query_db(
    query: str,
    args: Union[Tuple[Any, ...], List[Any]] = (),
    one: bool = False,
    db: Optional[DbConnection] = None,
) -> Any:
    """Execute a parameterized SELECT query on either SQLite or PostgreSQL."""
    conn = db or get_db()
    try:
        cursor = conn.execute(query, args)
        results = cursor.fetchall()
        cursor.close()
        return (results[0] if results else None) if one else results
    except DatabaseError as exc:
        logger.error("Query failed: %s | Error: %s", query, exc)
        raise


def execute_db(
    query: str,
    args: Union[Tuple[Any, ...], List[Any]] = (),
    commit: bool = True,
    db: Optional[DbConnection] = None,
) -> Tuple[int, int]:
    """
    Execute a parameterized INSERT, UPDATE, or DELETE statement.
    Returns `(lastrowid, rowcount)` across both SQLite and PostgreSQL.
    """
    conn = db or get_db()
    try:
        if is_postgres_connection(conn):
            cursor = conn.execute(query, args, returning_id=True)  # type: ignore[call-arg]
        else:
            cursor = conn.execute(query, args)
        if commit:
            conn.commit()
        last_id = int(cursor.lastrowid) if cursor.lastrowid is not None else 0
        row_count = cursor.rowcount
        cursor.close()
        return last_id, row_count
    except Exception as exc:
        if commit:
            try:
                conn.rollback()
            except DatabaseError:
                pass
        logger.error("Execute failed: %s | Error: %s", query, exc)
        raise


def execute_many(
    query: str,
    seq_of_args: List[Union[Tuple[Any, ...], List[Any]]],
    commit: bool = True,
    db: Optional[DbConnection] = None,
) -> int:
    """Execute a parameterized batch query over a sequence of parameter tuples."""
    conn = db or get_db()
    try:
        cursor = conn.executemany(query, seq_of_args)
        if commit:
            conn.commit()
        total = cursor.rowcount
        cursor.close()
        return total
    except Exception as exc:
        if commit:
            try:
                conn.rollback()
            except DatabaseError:
                pass
        logger.error("Batch execution failed: %s | Records: %d | Error: %s", query, len(seq_of_args), exc)
        raise


def list_tables(db: Optional[DbConnection] = None) -> List[str]:
    """Return user table names in the active SQLite or PostgreSQL database."""
    conn = db or get_db()
    if is_postgres_connection(conn):
        rows = query_db(
            """SELECT table_name AS name
               FROM information_schema.tables
               WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
               ORDER BY table_name;""",
            db=conn,
        )
    else:
        rows = query_db(
            """SELECT name
               FROM sqlite_master
               WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
               ORDER BY name;""",
            db=conn,
        )
    return [str(r["name"]) for r in rows]


@click.command("init-db")
@click.option(
    "--drop",
    is_flag=True,
    default=False,
    help="Drop all existing tables before initializing.",
)
@with_appcontext
def init_db_command(drop: bool) -> None:
    """
    Initialize database schema (SQLite or PostgreSQL) and seed navigation settings.
    Usage: flask init-db [--drop]
    """
    from database.init_db import init_database, verify_database
    click.echo(f"Initializing database (drop_existing={drop})...")
    init_database(drop_existing=drop)
    if verify_database():
        click.echo("Database initialized successfully.")
    else:
        click.echo("Error: Database verification failed.", err=True)


def init_app(app) -> None:
    """Register database teardown handler and Flask CLI commands with the app."""
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
