"""
database/_seed_floors.py — Main Academic Block & Floors Seeder
==============================================================
Idempotent seeder for the Main Academic Block building and all 6 floors.
Safe to import without side effects; only writes to SQLite when invoked explicitly.
"""

import os
import sqlite3
from typing import Any, List, Tuple
from database.db import is_postgres_connection

FLOORS_DATA: List[Tuple[int, str, str]] = [
    (-2, "Basement 2 (Ground Floor 2)", "maps/basement2 (Underground 2).svg"),
    (-1, "Basement 1 (Underground 1)",  "maps/basement1 (Underground 1).svg"),
    ( 0, "Ground Floor",                "maps/ground_floor.svg"),
    ( 1, "First Floor",                 "maps/first_floor.svg"),
    ( 2, "Second Floor",                "maps/second_floor.svg"),
    ( 3, "Third Floor",                 "maps/third_floor_plan.svg"),
]


def seed_floors(conn: Any) -> int:
    """Insert or update the Main Academic Block building and its 6 floors."""
    if not is_postgres_connection(conn):
        conn.execute("PRAGMA foreign_keys = ON;")
    with conn:
        conn.execute(
            "INSERT INTO buildings (building_code, building_name, description) "
            "VALUES (?, ?, ?) ON CONFLICT (building_code) DO NOTHING",
            (
                "MAIN",
                "Main Academic Block",
                "Primary college building with Basement 2, Basement 1, Ground Floor, "
                "First Floor, Second Floor, and Third Floor.",
            ),
        )
        bld_id = conn.execute(
            "SELECT id FROM buildings WHERE building_code = ?", ("MAIN",)
        ).fetchone()[0]

        for floor_number, floor_name, map_path in FLOORS_DATA:
            conn.execute(
                "INSERT INTO floors (building_id, floor_number, floor_name, map_path) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (building_id, floor_number) DO UPDATE SET "
                "floor_name = excluded.floor_name, map_path = excluded.map_path",
                (bld_id, floor_number, floor_name, map_path),
            )
    return len(FLOORS_DATA)


if __name__ == "__main__":
    db_path = os.path.join(os.path.dirname(__file__), "campus.db")
    connection = sqlite3.connect(db_path)
    seeded = seed_floors(connection)
    b_cnt = connection.execute("SELECT COUNT(*) FROM buildings").fetchone()[0]
    f_cnt = connection.execute("SELECT COUNT(*) FROM floors").fetchone()[0]
    connection.close()
    print(f"Seeded {seeded} floors (Buildings: {b_cnt}, Floors: {f_cnt}).")
