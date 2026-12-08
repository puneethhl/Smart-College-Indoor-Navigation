"""
database/db.py — Database Connection & Query Interface
======================================================
Provides thread-safe SQLite connection management, transaction handling,
parameterized query helpers, and Flask CLI integration for the Smart College
Indoor Navigation System.

Requirements Met:
- Uses standard library `sqlite3`.
- Reusable connection factory `get_db()`.
- Enforces `PRAGMA foreign_keys = ON` on every connection.
- Transaction context manager `transaction()`.
- Safe parameterized queries (`query_db`, `execute_db`, `execute_many`).
- Proper error handling with detailed logging and rollback.
- Flask CLI command `flask init-db` for schema initialization.
"""

import sqlite3
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, List, Optional, Tuple, Union

import click
from flask import current_app, g
from flask.cli import with_appcontext

from config import resolve_database_path

logger = logging.getLogger(__name__)


def get_db(db_path: Optional[Union[str, Path]] = None) -> sqlite3.Connection:
    """
    Retrieve or create the SQLite database connection for the current context.

    If called within a Flask application context, the connection is cached on
    the `g` object and automatically closed when the request completes.
    If called outside an application context, a standalone connection is returned.

    Parameters
    ----------
    db_path : Optional[Union[str, Path]]
        Explicit path to the SQLite file. If None, uses the app configuration
        or BaseConfig.DATABASE_PATH.

    Returns
    -------
    sqlite3.Connection
        Active SQLite connection with foreign keys enabled and row_factory configured.
    """
    if current_app:
        if "db" not in g:
            path = db_path or current_app.config.get("DATABASE_PATH") or resolve_database_path()
            g.db = _create_connection(path)
        return g.db

    path = db_path or resolve_database_path()
    return _create_connection(path)


def _create_connection(path: Union[str, Path]) -> sqlite3.Connection:
    """
    Establish a configured SQLite connection.

    Ensures parent directories exist, activates foreign keys, and sets Row factory.
    """
    path_obj = Path(path).resolve()
    path_obj.parent.mkdir(parents=True, exist_ok=True)

    try:
        conn = sqlite3.connect(
            str(path_obj),
            timeout=15.0,
            check_same_thread=False
        )
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error as e:
        logger.critical("Failed to connect to SQLite database at %s: %s", path_obj, e)
        raise


def close_db(error: Optional[BaseException] = None) -> None:
    """
    Close the database connection at the end of the Flask request lifecycle.
    Registered via app.teardown_appcontext.
    """
    db = g.pop("db", None) if "db" in g else None
    if db is not None:
        db.close()
        logger.debug("Database connection closed for request context.")


@contextmanager
def transaction(db: Optional[sqlite3.Connection] = None) -> Generator[sqlite3.Connection, None, None]:
    """
    Context manager providing atomic transaction execution.

    Yields the active SQLite connection. Automatically commits upon normal exit
    or rolls back if an exception is raised.

    Usage
    -----
    with transaction() as conn:
        execute_db("INSERT INTO ...", args, db=conn, commit=False)
        execute_db("UPDATE ...", args, db=conn, commit=False)
    # Automatically committed here

    Parameters
    ----------
    db : Optional[sqlite3.Connection]
        Explicit connection to use. If None, retrieves `get_db()`.
    """
    conn = db or get_db()
    try:
        yield conn
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except sqlite3.Error as rb_err:
            logger.warning("Rollback error during transaction recovery: %s", rb_err)
        logger.error("Transaction rolled back due to error: %s", exc)
        raise


def query_db(
    query: str,
    args: Union[Tuple[Any, ...], List[Any]] = (),
    one: bool = False,
    db: Optional[sqlite3.Connection] = None
) -> Any:
    """
    Execute a parameterized SELECT query against the database.

    Parameters
    ----------
    query : str
        SQL query string with `?` placeholders.
    args : tuple or list
        Values to bind safely to placeholders.
    one : bool
        If True, returns a single row (or None). If False, returns a list of rows.
    db : Optional[sqlite3.Connection]
        Explicit connection to use. If omitted, uses get_db().

    Returns
    -------
    sqlite3.Row | list[sqlite3.Row] | None
    """
    conn = db or get_db()
    try:
        cursor = conn.execute(query, args)
        results = cursor.fetchall()
        cursor.close()
        return (results[0] if results else None) if one else results
    except sqlite3.Error as e:
        logger.error("Query failed: %s | Args: %s | Error: %s", query, args, e)
        raise


def execute_db(
    query: str,
    args: Union[Tuple[Any, ...], List[Any]] = (),
    commit: bool = True,
    db: Optional[sqlite3.Connection] = None
) -> Tuple[int, int]:
    """
    Execute a parameterized INSERT, UPDATE, or DELETE statement.

    Parameters
    ----------
    query : str
        SQL statement string with `?` placeholders.
    args : tuple or list
        Values to bind safely to placeholders.
    commit : bool
        Whether to commit the transaction immediately (default True).
    db : Optional[sqlite3.Connection]
        Explicit connection to use.

    Returns
    -------
    tuple[int, int]
        (lastrowid, rowcount)
    """
    conn = db or get_db()
    try:
        cursor = conn.execute(query, args)
        if commit:
            conn.commit()
        last_id = cursor.lastrowid
        row_count = cursor.rowcount
        cursor.close()
        return last_id, row_count
    except Exception as e:
        if commit:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        logger.error("Execute failed: %s | Args: %s | Error: %s", query, args, e)
        raise


def execute_many(
    query: str,
    seq_of_args: List[Union[Tuple[Any, ...], List[Any]]],
    commit: bool = True,
    db: Optional[sqlite3.Connection] = None
) -> int:
    """
    Execute a parameterized query over a sequence of parameter sets (batch insert/update).

    Parameters
    ----------
    query : str
        SQL statement string.
    seq_of_args : list of tuples/lists
        Sequence of parameter sets.
    commit : bool
        Whether to commit upon completion.
    db : Optional[sqlite3.Connection]
        Explicit connection to use.

    Returns
    -------
    int
        Total number of affected rows.
    """
    conn = db or get_db()
    try:
        cursor = conn.executemany(query, seq_of_args)
        if commit:
            conn.commit()
        total = cursor.rowcount
        cursor.close()
        return total
    except Exception as e:
        if commit:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        logger.error("Batch execution failed: %s | Records: %d | Error: %s", query, len(seq_of_args), e)
        raise


@click.command("init-db")
@click.option(
    "--drop",
    is_flag=True,
    default=False,
    help="Drop all existing tables before initializing."
)
@with_appcontext
def init_db_command(drop: bool) -> None:
    """
    Initialize SQLite database schema and seed navigation algorithm settings.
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
    """
    Register database teardown handler and Flask CLI commands with the app.
    """
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
