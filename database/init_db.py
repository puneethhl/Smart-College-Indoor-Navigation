"""
database/init_db.py — Dual SQLite & PostgreSQL Schema Initialization
====================================================================
Initializes the database schema from `schema.sql` (SQLite) or
`schema_postgres.sql` (PostgreSQL / Neon) and seeds default algorithmic
parameters in `navigation_settings`.

Rules adhered to:
- Enforces foreign keys.
- Sets up tables, indexes, and constraints for the active dialect.
- Seeds ONLY algorithmic/system parameters in `navigation_settings`.
- Does NOT insert any invented college buildings, rooms, nodes, or fake distances.
- Never uses a hardcoded administrator password.
"""

import argparse
import logging
import os
from pathlib import Path
import re
import sys
from typing import List, Optional, Union

from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import normalize_database_url, redact_database_url, resolve_database_path
from database.db import _create_connection, is_postgres_connection, list_tables

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
POSTGRES_SCHEMA_PATH = Path(__file__).resolve().parent / "schema_postgres.sql"

EXPECTED_TABLES = {
    "buildings",
    "floors",
    "rooms",
    "facilities",
    "navigation_nodes",
    "staircases",
    "navigation_edges",
    "administrators",
    "uploaded_maps",
    "navigation_settings",
}

DROP_ORDER_TABLES = [
    "navigation_edges",
    "staircases",
    "navigation_nodes",
    "uploaded_maps",
    "facilities",
    "rooms",
    "floors",
    "buildings",
    "administrators",
    "navigation_settings",
]

DEFAULT_NAVIGATION_SETTINGS = [
    (
        "walking_speed_mps",
        "1.4",
        "float",
        "Average human indoor walking speed in metres per second (1.4 m/s ~ 5.0 km/h).",
    ),
    (
        "stair_penalty_seconds",
        "15.0",
        "float",
        "Time penalty (in seconds) added for each staircase transition between floors.",
    ),
    (
        "elevator_wait_seconds",
        "30.0",
        "float",
        "Average wait and transit delay (in seconds) when taking an elevator.",
    ),
    (
        "k_shortest_paths_count",
        "3",
        "int",
        "Default number of loopless alternative routes computed by Yen's algorithm.",
    ),
    (
        "accessible_only_default",
        "0",
        "boolean",
        "Default preference for step-free routes (1 = avoid stairs, 0 = all walkable paths).",
    ),
    (
        "map_coordinate_scale",
        "1.0",
        "float",
        "Global conversion ratio from SVG canvas pixel coordinates to real-world metres.",
    ),
    (
        "max_route_search_limit",
        "15",
        "int",
        "Configurable maximum number of distinct loopless alternative routes searched by Yen's algorithm.",
    ),
]


def split_sql_statements(sql_script: str) -> List[str]:
    """Split a DDL SQL script on top-level semicolons while ignoring `--` line comments."""
    cleaned_lines = []
    for line in sql_script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        cleaned_lines.append(line)
    joined = "\n".join(cleaned_lines)
    stmts = [part.strip() for part in re.split(r";\s*(?:\n|$)", joined) if part.strip()]
    return stmts


def _resolve_target(db_path: Optional[Union[str, Path]]) -> Union[str, Path]:
    if db_path is not None:
        return db_path
    env_url = normalize_database_url(os.getenv("DATABASE_URL"))
    if env_url:
        return env_url
    return resolve_database_path()


def init_database(
    db_path: Optional[Union[str, Path]] = None,
    drop_existing: bool = False,
) -> None:
    """
    Initialize database schema (SQLite or PostgreSQL) and seed algorithm settings.
    """
    target = _resolve_target(db_path)
    safe_target = redact_database_url(target) if isinstance(target, str) else str(target)
    logger.info("Initializing database at: %s", safe_target)

    conn = _create_connection(target)
    is_pg = is_postgres_connection(conn)
    schema_file = POSTGRES_SCHEMA_PATH if is_pg else SCHEMA_PATH

    if not schema_file.exists():
        conn.close()
        raise FileNotFoundError(f"Schema file not found at {schema_file}")

    schema_sql = schema_file.read_text(encoding="utf-8")

    try:
        with conn:
            if drop_existing:
                logger.warning("Dropping existing tables due to --drop flag...")
                if is_pg:
                    for tbl in DROP_ORDER_TABLES:
                        conn.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE;")
                else:
                    conn.execute("PRAGMA foreign_keys = OFF;")
                    for tbl in DROP_ORDER_TABLES:
                        conn.execute(f"DROP TABLE IF EXISTS {tbl};")
                    conn.execute("PRAGMA foreign_keys = ON;")
                logger.info("Existing tables dropped.")

            if is_pg:
                for stmt in split_sql_statements(schema_sql):
                    conn.execute(stmt)
            else:
                conn.executescript(schema_sql)  # type: ignore[union-attr]
            logger.info("Database schema and indexes created successfully (%s).", "postgres" if is_pg else "sqlite")

            insert_settings_sql = """
            INSERT INTO navigation_settings (setting_key, setting_value, setting_type, description)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (setting_key) DO UPDATE SET
                description = excluded.description,
                updated_at = CURRENT_TIMESTAMP;
            """
            conn.executemany(insert_settings_sql, DEFAULT_NAVIGATION_SETTINGS)
            logger.info("Seeded %d system navigation parameters.", len(DEFAULT_NAVIGATION_SETTINGS))

            ensure_default_admin(conn)
    finally:
        conn.close()

    logger.info("Database initialization completed successfully.")


def ensure_default_admin(conn) -> None:
    """
    Bootstrap an initial administrator account ONLY when `administrators` is empty
    AND `COLLEGE_NAV_ADMIN_PASSWORD` is explicitly set in the environment.
    Never uses a hardcoded fallback password and never alters existing admin records.
    """
    row = conn.execute("SELECT COUNT(*) AS cnt FROM administrators;").fetchone()
    if row and row["cnt"] > 0:
        return
    admin_pw = os.getenv("COLLEGE_NAV_ADMIN_PASSWORD", "")
    if not admin_pw:
        logger.info(
            "No administrator account seeded: set COLLEGE_NAV_ADMIN_USERNAME and "
            "COLLEGE_NAV_ADMIN_PASSWORD environment variables to bootstrap an admin."
        )
        return
    default_user = os.getenv("COLLEGE_NAV_ADMIN_USERNAME", "admin").strip() or "admin"
    pw_hash = generate_password_hash(admin_pw)
    conn.execute(
        """INSERT INTO administrators (username, password_hash, email, role, is_active)
           VALUES (?, ?, ?, 'superadmin', 1);""",
        (default_user, pw_hash, f"{default_user}@campus.local"),
    )
    logger.info("Bootstrapped superadmin account '%s' from environment.", default_user)


def verify_database(db_path: Optional[Union[str, Path]] = None) -> bool:
    """Verify that all 10 expected schema tables and navigation parameters exist."""
    target = _resolve_target(db_path)
    conn = _create_connection(target)
    try:
        tables = set(list_tables(conn))
        missing = EXPECTED_TABLES - tables
        if missing:
            logger.error("Verification failed! Missing tables: %s", missing)
            return False

        settings_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM navigation_settings;"
        ).fetchone()["cnt"]

        logger.info("Verification passed: Found %d tables and %d settings.", len(tables), settings_count)
        return True
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize College Navigation database (SQLite or PostgreSQL).")
    parser.add_argument(
        "--drop",
        action="store_true",
        help="Drop all existing tables before initializing (destructive).",
    )
    args = parser.parse_args()

    init_database(drop_existing=args.drop)
    if not verify_database():
        sys.exit(1)
    logger.info("Ready for use.")
