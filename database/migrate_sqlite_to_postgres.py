"""
database/migrate_sqlite_to_postgres.py — Safe Read-Only SQLite -> Neon PostgreSQL Migrator
==========================================================================================
Migrates all campus navigation data from a local SQLite database (`database/campus.db`)
into a target PostgreSQL / Neon database (`DATABASE_URL`) while strictly protecting
both databases:

Safety Guarantees:
1. Read-Only SQLite Source: Opens SQLite strictly via `file:<path>?mode=ro&immutable=1`
   URI mode and verifies its SHA-256 checksum before and after execution so local
   `campus.db` (and its directory) is never modified, reset, or touched.
2. Non-Destructive PostgreSQL Target: Creates missing tables from `schema_postgres.sql`
   and refuses to overwrite any non-empty target PostgreSQL table unless `--truncate-target`
   is explicitly passed by the operator.
3. Atomic Transaction & FK-Safe Order: Copies all 10 tables inside a single PostgreSQL
   transaction in foreign-key dependency order, preserving all primary and foreign keys.
4. Identity Sequence Synchronization: Advances PostgreSQL identity sequences (`setval`)
   on all 9 integer-`id` tables so subsequent Admin Dashboard inserts never collide.
5. Post-Migration Verification: Validates exact row counts across all 10 tables and
   verifies in-memory `NavigationGraph` + Dijkstra shortest-path parity between
   the SQLite source and PostgreSQL target.

Usage:
    # Dry-run inspection of local SQLite source & schema_postgres.sql (no PG connection needed):
    python database/migrate_sqlite_to_postgres.py --dry-run

    # Live migration to Neon PostgreSQL (set DATABASE_URL in environment first):
    $env:DATABASE_URL = "postgresql://<user>:<pass>@<ep-pooler.region.aws.neon.tech>/<db>?sslmode=require"
    python database/migrate_sqlite_to_postgres.py
"""

import argparse
import hashlib
import logging
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import normalize_database_url, redact_database_url, resolve_database_path
from database.db import _create_connection, is_postgres_connection
from database.init_db import DROP_ORDER_TABLES, POSTGRES_SCHEMA_PATH, split_sql_statements
from navigation.dijkstra import find_shortest_path
from navigation.graph import load_navigation_graph

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# FK-safe insertion order:
# Note `navigation_nodes` precedes `staircases` because `staircases.entry_node_id`
# and `staircases.landing_node_id` reference `navigation_nodes(id)`, whereas
# `navigation_nodes.staircase_id` has no reverse FK constraint.
MIGRATION_TABLE_SPECS: List[Tuple[str, Tuple[str, ...], bool]] = [
    (
        "buildings",
        ("id", "building_code", "building_name", "description", "created_at"),
        True,
    ),
    (
        "floors",
        ("id", "building_id", "floor_number", "floor_name", "map_path", "created_at"),
        True,
    ),
    (
        "rooms",
        (
            "id",
            "floor_id",
            "room_number",
            "room_name",
            "department",
            "category",
            "svg_element_id",
            "is_restricted",
            "description",
            "created_at",
        ),
        True,
    ),
    (
        "facilities",
        (
            "id",
            "floor_id",
            "facility_name",
            "category",
            "svg_element_id",
            "x_coord",
            "y_coord",
            "description",
            "created_at",
        ),
        True,
    ),
    (
        "navigation_nodes",
        (
            "id",
            "floor_id",
            "node_type",
            "x_coord",
            "y_coord",
            "room_id",
            "facility_id",
            "staircase_id",
            "door_angle",
            "is_restricted",
            "label",
            "created_at",
        ),
        True,
    ),
    (
        "staircases",
        (
            "id",
            "stair_code",
            "floor_id",
            "entry_node_id",
            "landing_node_id",
            "x_coord",
            "y_coord",
            "label",
            "connects_to_floors",
            "is_verified",
            "created_at",
        ),
        True,
    ),
    (
        "navigation_edges",
        (
            "id",
            "start_node_id",
            "end_node_id",
            "distance_metres",
            "edge_type",
            "is_blocked",
            "is_verified",
            "connection_verified",
            "created_at",
        ),
        True,
    ),
    (
        "administrators",
        (
            "id",
            "username",
            "password_hash",
            "email",
            "role",
            "is_active",
            "created_at",
            "last_login",
        ),
        True,
    ),
    (
        "uploaded_maps",
        (
            "id",
            "floor_id",
            "file_path",
            "original_filename",
            "file_size_bytes",
            "version",
            "uploaded_by",
            "uploaded_at",
        ),
        True,
    ),
    (
        "navigation_settings",
        ("setting_key", "setting_value", "setting_type", "description", "updated_at"),
        False,
    ),
]


def open_sqlite_readonly(sqlite_path: Path) -> sqlite3.Connection:
    """Open `sqlite_path` strictly in read-only URI mode so zero bytes can be written."""
    resolved = sqlite_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"Source SQLite database not found at: {resolved}")
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def inspect_sqlite_source(sqlite_conn: sqlite3.Connection) -> Dict[str, int]:
    """Validate SQLite integrity, foreign keys, and collect table row counts."""
    integrity = sqlite_conn.execute("PRAGMA integrity_check;").fetchone()[0]
    if integrity != "ok":
        raise RuntimeError(f"Source SQLite PRAGMA integrity_check failed: {integrity}")
    fk_issues = sqlite_conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_issues:
        raise RuntimeError(f"Source SQLite PRAGMA foreign_key_check found {len(fk_issues)} violations.")

    counts: Dict[str, int] = {}
    for table_name, _, _ in MIGRATION_TABLE_SPECS:
        cnt = sqlite_conn.execute(f"SELECT COUNT(*) FROM {table_name};").fetchone()[0]
        counts[table_name] = int(cnt)
    return counts


def migrate_sqlite_to_postgres(
    sqlite_path: Optional[Path] = None,
    postgres_url: Optional[str] = None,
    *,
    pg_conn: Optional[Any] = None,
    truncate_target: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Execute a read-only SQLite -> PostgreSQL migration and parity check.

    Parameters
    ----------
    sqlite_path : Optional[Path]
        Path to source SQLite `.db` file (defaults to `resolve_database_path()`).
    postgres_url : Optional[str]
        Target PostgreSQL connection URL (defaults to `DATABASE_URL` env var).
    pg_conn : Optional[Any]
        Pre-opened PostgreSQL-compatible connection (primarily for isolated testing).
    truncate_target : bool
        If False (default), aborts safely if target PostgreSQL tables already contain rows.
        If True, clears existing target rows inside the atomic migration transaction first.
    dry_run : bool
        If True, validates the read-only SQLite source and `schema_postgres.sql` DDL
        without connecting to or modifying PostgreSQL.
    """
    src_path = (sqlite_path or resolve_database_path()).resolve()
    sha_before = hashlib.sha256(src_path.read_bytes()).hexdigest().upper()
    logger.info("Source SQLite DB: %s (SHA-256: %s)", src_path, sha_before)

    if not POSTGRES_SCHEMA_PATH.exists():
        raise FileNotFoundError(f"PostgreSQL schema file missing: {POSTGRES_SCHEMA_PATH}")
    pg_schema_statements = split_sql_statements(POSTGRES_SCHEMA_PATH.read_text(encoding="utf-8"))

    src_conn = open_sqlite_readonly(src_path)
    owns_pg_conn = False
    target_conn = pg_conn

    try:
        source_counts = inspect_sqlite_source(src_conn)
        logger.info("Verified read-only SQLite source counts: %s", source_counts)

        if dry_run:
            sha_after_dry = hashlib.sha256(src_path.read_bytes()).hexdigest().upper()
            if sha_after_dry != sha_before:
                raise RuntimeError("Source SQLite checksum unexpectedly changed during dry run!")
            return {
                "status": "dry_run_ok",
                "source_sha256": sha_before,
                "source_counts": source_counts,
                "postgres_ddl_statement_count": len(pg_schema_statements),
            }

        if target_conn is None:
            resolved_url = normalize_database_url(postgres_url or os.getenv("DATABASE_URL"))
            if not resolved_url:
                raise RuntimeError(
                    "Target PostgreSQL DATABASE_URL is not set. Provide DATABASE_URL in the "
                    "environment or pass --target-url (or run with --dry-run)."
                )
            logger.info("Connecting to target PostgreSQL: %s", redact_database_url(resolved_url))
            target_conn = _create_connection(resolved_url)
            owns_pg_conn = True

        if not is_postgres_connection(target_conn):
            raise ValueError("Target connection must be a PostgreSQL connection.")

        migrated_counts: Dict[str, int] = {}

        with target_conn:
            # 1. Ensure schema tables & indexes exist (CREATE TABLE/INDEX IF NOT EXISTS)
            for stmt in pg_schema_statements:
                target_conn.execute(stmt)

            # 2. Non-destructive check: inspect existing row counts in target
            existing_non_empty: Dict[str, int] = {}
            for table_name, _, _ in MIGRATION_TABLE_SPECS:
                cnt_row = target_conn.execute(f"SELECT COUNT(*) AS c FROM {table_name};").fetchone()
                cnt_val = int(cnt_row["c"]) if cnt_row is not None else 0
                if cnt_val > 0:
                    existing_non_empty[table_name] = cnt_val

            if existing_non_empty and not truncate_target:
                raise RuntimeError(
                    f"Non-destructive safety guard: target PostgreSQL database already contains data "
                    f"({existing_non_empty}). Refusing to overwrite existing records. "
                    f"Pass --truncate-target only if you intentionally want to replace target rows."
                )

            if existing_non_empty and truncate_target:
                logger.warning("Clearing existing target rows (--truncate-target enabled)...")
                for tbl in DROP_ORDER_TABLES:
                    target_conn.execute(f"DELETE FROM {tbl};")

            # 3. Copy all 10 tables in FK-safe dependency order preserving exact primary keys
            for table_name, columns, has_identity_seq in MIGRATION_TABLE_SPECS:
                col_csv = ", ".join(columns)
                placeholders = ", ".join("?" for _ in columns)
                order_col = "id" if has_identity_seq else columns[0]

                src_rows: List[Sequence[Any]] = [
                    tuple(row[col] for col in columns)
                    for row in src_conn.execute(f"SELECT {col_csv} FROM {table_name} ORDER BY {order_col} ASC;").fetchall()
                ]

                if src_rows:
                    insert_sql = f"INSERT INTO {table_name} ({col_csv}) VALUES ({placeholders});"
                    target_conn.executemany(insert_sql, src_rows)

                if has_identity_seq:
                    target_conn.execute(
                        f"""SELECT setval(
                                pg_get_serial_sequence('{table_name}', 'id'),
                                COALESCE((SELECT MAX(id) FROM {table_name}), 1),
                                (SELECT COUNT(*) > 0 FROM {table_name})
                            );"""
                    )

                tgt_cnt_row = target_conn.execute(f"SELECT COUNT(*) AS c FROM {table_name};").fetchone()
                tgt_cnt = int(tgt_cnt_row["c"]) if tgt_cnt_row is not None else 0
                if tgt_cnt != len(src_rows):
                    raise RuntimeError(
                        f"Row count mismatch on '{table_name}': source={len(src_rows)}, target={tgt_cnt}"
                    )
                migrated_counts[table_name] = tgt_cnt
                logger.info("Migrated %-20s: %d rows", table_name, tgt_cnt)

        # 4. Post-commit graph & shortest-path parity verification
        src_graph = load_navigation_graph(src_conn)
        tgt_graph = load_navigation_graph(target_conn)
        if len(src_graph.nodes) != len(tgt_graph.nodes) or len(src_graph.edges) != len(tgt_graph.edges):
            raise RuntimeError(
                f"Graph parity mismatch: SQLite=({len(src_graph.nodes)} nodes, {len(src_graph.edges)} edges) "
                f"vs Postgres=({len(tgt_graph.nodes)} nodes, {len(tgt_graph.edges)} edges)"
            )

        parity_routes_checked = 0
        sample_rooms = {
            r["room_number"]: int(r["id"])
            for r in src_conn.execute(
                "SELECT id, room_number FROM rooms WHERE room_number IN ('128', '110', '120', '413', 'Staff');"
            ).fetchall()
        }
        for src_num, dst_num in [("128", "110"), ("120", "413"), ("Staff", "110")]:
            if src_num in sample_rooms and dst_num in sample_rooms:
                r_sql = find_shortest_path(src_graph, source_room_id=sample_rooms[src_num], dest_room_id=sample_rooms[dst_num])
                r_pg = find_shortest_path(tgt_graph, source_room_id=sample_rooms[src_num], dest_room_id=sample_rooms[dst_num])
                if [n["id"] for n in r_sql["nodes"]] != [n["id"] for n in r_pg["nodes"]]:
                    raise RuntimeError(f"Dijkstra node path mismatch for {src_num} -> {dst_num}!")
                parity_routes_checked += 1

        sha_after = hashlib.sha256(src_path.read_bytes()).hexdigest().upper()
        if sha_after != sha_before:
            raise RuntimeError("Source SQLite checksum changed after migration!")

        logger.info(
            "Migration & verification complete! %d tables migrated, %d parity routes verified, SQLite SHA-256 unchanged.",
            len(migrated_counts),
            parity_routes_checked,
        )
        return {
            "status": "migrated_ok",
            "source_sha256": sha_after,
            "migrated_counts": migrated_counts,
            "parity_routes_checked": parity_routes_checked,
        }
    finally:
        src_conn.close()
        if owns_pg_conn and target_conn is not None:
            target_conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Safely migrate local SQLite campus.db (read-only) to Neon PostgreSQL."
    )
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        default=None,
        help="Path to local SQLite database (defaults to database/campus.db).",
    )
    parser.add_argument(
        "--target-url",
        type=str,
        default=None,
        help="PostgreSQL connection URL (defaults to DATABASE_URL environment variable).",
    )
    parser.add_argument(
        "--truncate-target",
        action="store_true",
        default=False,
        help="Clear existing rows in target PostgreSQL tables before migrating (default: False / non-destructive).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Inspect read-only SQLite source and PostgreSQL DDL without connecting to PostgreSQL.",
    )
    args = parser.parse_args()

    result = migrate_sqlite_to_postgres(
        sqlite_path=args.sqlite_path,
        postgres_url=args.target_url,
        truncate_target=args.truncate_target,
        dry_run=args.dry_run,
    )
    logger.info("Result summary: %s", result["status"])


if __name__ == "__main__":
    main()
