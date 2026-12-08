"""
database/init_db.py — Database Initialization Script
====================================================
Initializes the SQLite database from `schema.sql` and sets up default system
configuration parameters in `navigation_settings`.

Rules adhered to:
- Enforces foreign keys.
- Sets up tables, indexes, and constraints.
- Seeds ONLY algorithmic/system parameters in `navigation_settings`.
- Does NOT insert any invented college buildings, rooms, nodes, or fake distances.

Usage:
    # Standalone execution via PowerShell:
    cd "c:\\MINI PROJECT 5TH SEM\\College_Navigation"
    ..\\.venv\\Scripts\\python.exe database\\init_db.py

    # Optional: Reset database from scratch:
    ..\\.venv\\Scripts\\python.exe database\\init_db.py --drop
"""


import os
import sys
import argparse
import logging
from pathlib import Path
from typing import Optional

from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import resolve_database_path
from database.db import _create_connection

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

DEFAULT_NAVIGATION_SETTINGS = [
    (
        "walking_speed_mps",
        "1.4",
        "float",
        "Average human indoor walking speed in metres per second (1.4 m/s ~ 5.0 km/h)."
    ),
    (
        "stair_penalty_seconds",
        "15.0",
        "float",
        "Time penalty (in seconds) added for each staircase transition between floors."
    ),
    (
        "elevator_wait_seconds",
        "30.0",
        "float",
        "Average wait and transit delay (in seconds) when taking an elevator."
    ),
    (
        "k_shortest_paths_count",
        "3",
        "int",
        "Default number of loopless alternative routes computed by Yen's algorithm."
    ),
    (
        "accessible_only_default",
        "0",
        "boolean",
        "Default preference for step-free routes (1 = avoid stairs, 0 = all walkable paths)."
    ),
    (
        "map_coordinate_scale",
        "1.0",
        "float",
        "Global conversion ratio from SVG canvas pixel coordinates to real-world metres."
    ),
    (
        "max_route_search_limit",
        "15",
        "int",
        "Configurable maximum number of distinct loopless alternative routes searched by Yen's algorithm."
    ),
]


def init_database(
    db_path: Optional[Path] = None,
    drop_existing: bool = False
) -> None:
    """
    Initialize SQLite database schema and seed algorithm settings.

    Parameters
    ----------
    db_path : Optional[Path]
        Target SQLite database path. Defaults to BaseConfig.DATABASE_PATH.
    drop_existing : bool
        If True, drops existing tables before re-creating the schema.
    """
    target_path = db_path or resolve_database_path()
    logger.info("Initializing database at: %s", target_path)

    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Schema file not found at {SCHEMA_PATH}")

    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        schema_sql = f.read()

    conn = _create_connection(target_path)

    try:
        with conn:
            if drop_existing:
                logger.warning("Dropping existing tables due to --drop flag...")
                conn.execute("PRAGMA foreign_keys = OFF;")
                tables = [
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
                for tbl in tables:
                    conn.execute(f"DROP TABLE IF EXISTS {tbl};")
                conn.execute("PRAGMA foreign_keys = ON;")
                logger.info("Existing tables dropped.")

            conn.executescript(schema_sql)
            logger.info("Database schema and indexes created successfully.")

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


def verify_database(db_path: Optional[Path] = None) -> bool:
    """
    Verify that all 10 expected schema tables and navigation parameters exist.
    """
    target_path = db_path or resolve_database_path()
    conn = _create_connection(target_path)
    try:
        tables = [
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        ]
        expected_tables = {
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
        missing = expected_tables - set(tables)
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
    parser = argparse.ArgumentParser(description="Initialize College Navigation SQLite database.")
    parser.add_argument(
        "--drop",
        action="store_true",
        help="Drop all existing tables before initializing (destructive)."
    )
    args = parser.parse_args()

    init_database(drop_existing=args.drop)
    if not verify_database():
        sys.exit(1)
    logger.info("Ready for use.")
