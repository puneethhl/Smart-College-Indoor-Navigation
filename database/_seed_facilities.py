"""
database/_seed_facilities.py — Blueprint-Verified Campus Facilities Seeder
===========================================================================
Seeds ONLY facilities whose exact locations are explicitly verified on the
six uploaded SVG floor maps (washrooms, waiting area, and building entrances).

IMPORTANT RULE:
- Drinking-water dispensers (`Water Dispenser`) are NOT drawn on the original
  six SVG blueprints and are therefore NOT invented here. Administrators can
  add verified drinking-water points later via the Admin Dashboard once their
  physical floor coordinates are confirmed.
"""

import os
import sqlite3
from typing import Any, Dict, List, Tuple
from database.db import is_postgres_connection

VERIFIED_FACILITIES: List[Tuple[int, str, str, str, float, float, float, float, str]] = [
    (0, "110 Boys Washroom", "Restroom (Men)", "facility-boys-washroom-110",
     960.0, 592.9, 913.0, 592.9, "Verified Men's Restroom (110) on Ground Floor South-East wing."),
    (0, "106 (Girls Washroom)", "Restroom (Women)", "facility-girls-washroom-106",
     240.3, 572.4, 200.0, 572.4, "Verified Women's Restroom (106) on Ground Floor South-West inner corridor."),
    (0, "Waiting Area", "Help Desk / Reception", "facility-waiting-area",
     874.7, 330.3, 911.0, 330.3, "Verified Visitor Waiting Area opposite Main Entrance on Ground Floor."),
    (0, "Main Entrance (MAIN ENTRY)", "Help Desk / Reception", "entrance-main",
     960.0, 378.0, 911.0, 378.0, "Verified Primary Campus Main Entrance on Ground Floor East wall."),
    (0, "Side Entry (North-West)", "Emergency Exit", "entrance-side-nw",
     257.4, 110.0, 257.4, 152.0, "Verified North-West Side Entrance between Room 127 and Room 128."),
    (0, "Side Entry (North-East)", "Emergency Exit", "entrance-side-ne",
     853.6, 110.0, 853.6, 152.0, "Verified North-East Side Entrance between Room 132 and Somalocha Office."),

    (1, "Boys Washroom (First Floor NE)", "Restroom (Men)", "facility-f1-boys-ne",
     960.0, 230.0, 925.0, 230.0, "Verified Men's Restroom on First Floor North-East wing."),
    (1, "Boys Washroom (First Floor SE)", "Restroom (Men)", "facility-f1-boys-se",
     960.0, 633.0, 925.0, 633.0, "Verified Men's Restroom on First Floor South-East wing."),
    (1, "Girls Washroom (217)", "Restroom (Women)", "facility-f1-girls-217",
     233.4, 569.6, 196.0, 569.6, "Verified Women's Restroom (217) on First Floor South-West inner corridor."),

    (2, "Girls Rest Room (Second Floor NE)", "Restroom (Women)", "facility-f2-girls-ne",
     916.7, 220.3, 905.0, 163.0, "Verified Women's Rest Room on Second Floor North-East corner."),
    (2, "Boys Washroom (Second Floor SE)", "Restroom (Men)", "facility-f2-boys-se",
     960.0, 614.3, 927.1, 671.0, "Verified Men's Restroom on Second Floor South-East wing."),
    (2, "314 (Girls Washroom)", "Restroom (Women)", "facility-f2-girls-314",
     232.5, 591.8, 197.0, 591.8, "Verified Women's Restroom (314) on Second Floor South-West inner corridor."),

    (3, "Boys Washroom (Third Floor NE)", "Restroom (Men)", "facility-f3-boys-ne",
     942.0, 164.7, 927.0, 164.7, "Verified Men's Restroom on Third Floor North-East bevel."),
    (3, "Girls Washroom (Third Floor SE)", "Restroom (Women)", "facility-f3-girls-se",
     960.0, 637.1, 927.0, 637.1, "Verified Women's Restroom on Third Floor South-East wing."),
]

FACILITY_CORRIDOR_ANCHORS: Dict[str, Tuple[float, float]] = {
    svg_id: (cx, cy)
    for (_, _, _, svg_id, _, _, cx, cy, _) in VERIFIED_FACILITIES
}


def seed_facilities(conn: Any) -> int:
    """
    Insert or update blueprint-verified facilities into `facilities` without
    removing or overwriting any user-added facilities.
    """
    if not is_postgres_connection(conn):
        conn.execute("PRAGMA foreign_keys = ON;")
    floors = {
        r[0]: r[1]
        for r in conn.execute("SELECT floor_number, id FROM floors;").fetchall()
    }

    inserted_or_updated = 0
    with conn:
        for fl_num, fname, cat, svg_id, x, y, _, _, desc in VERIFIED_FACILITIES:
            if fl_num not in floors:
                continue
            fid = floors[fl_num]
            existing = conn.execute(
                "SELECT id FROM facilities WHERE floor_id = ? AND (svg_element_id = ? OR facility_name = ?);",
                (fid, svg_id, fname),
            ).fetchone()
            if existing:
                conn.execute(
                    """UPDATE facilities
                       SET facility_name = ?, category = ?, svg_element_id = ?,
                           x_coord = ?, y_coord = ?, description = ?
                       WHERE id = ?;""",
                    (fname, cat, svg_id, x, y, desc, existing[0]),
                )
            else:
                conn.execute(
                    """INSERT INTO facilities
                       (floor_id, facility_name, category, svg_element_id, x_coord, y_coord, description)
                       VALUES (?, ?, ?, ?, ?, ?, ?);""",
                    (fid, fname, cat, svg_id, x, y, desc),
                )
            inserted_or_updated += 1

    return inserted_or_updated


if __name__ == "__main__":
    db_path = os.path.join(os.path.dirname(__file__), "campus.db")
    connection = sqlite3.connect(db_path)
    cnt = seed_facilities(connection)
    total = connection.execute("SELECT COUNT(*) FROM facilities;").fetchone()[0]
    connection.close()
    print(f"Seeded {cnt} blueprint-verified facilities (Total in DB: {total}).")
