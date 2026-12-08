"""
tests/test_directions.py — Step 9 Interactive Navigation & Directions Tests
=========================================================================
Validates:
- Written turn-by-turn instructions derived from verified graph coordinates
- Geometric turn classification (left/right/straight) matches SVG coordinates
- Multi-floor staircase steps included in directions
- UI contains below-the-map turn-by-turn panel, current floor, next point, next stair, and restart
- Map overlay renders directional arrows and staircase highlights without modifying SVGs
"""

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app import create_app
from config import BaseConfig
from database.init_db import init_database
from database._seed_navigation_graph import seed_navigation_graph
from database._seed_rooms import rooms_data
from navigation.graph import NavNode
from navigation.route_builder import _turn_direction
from tests.test_navigation_graph import EXPECTED_SVG_HASHES


@pytest.fixture(scope="module")
def dir_client(tmp_path_factory):
    """Isolated Flask test client + seeded SQLite DB for Step 9."""
    db_file = tmp_path_factory.mktemp("dir_db") / "test_dir_campus.db"
    init_database(db_path=db_file, drop_existing=True)

    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA foreign_keys = ON;")

    conn.execute(
        "INSERT INTO buildings (building_code, building_name, description) VALUES (?, ?, ?)",
        ("MAIN", "Main Academic Block", "Test Main Block"),
    )
    bld_id = conn.execute("SELECT id FROM buildings WHERE building_code = 'MAIN'").fetchone()[0]

    floors = [
        (-2, "Basement 2 (Ground Floor 2)", "maps/basement2 (Underground 2).svg"),
        (-1, "Basement 1 (Underground 1)",  "maps/basement1 (Underground 1).svg"),
        ( 0, "Ground Floor",                "maps/ground_floor.svg"),
        ( 1, "First Floor",                 "maps/first_floor.svg"),
        ( 2, "Second Floor",                "maps/second_floor.svg"),
        ( 3, "Third Floor",                 "maps/third_floor_plan.svg"),
    ]
    floor_map = {}
    for num, name, mpath in floors:
        cur = conn.execute(
            "INSERT INTO floors (building_id, floor_number, floor_name, map_path) VALUES (?, ?, ?, ?)",
            (bld_id, num, name, mpath),
        )
        floor_map[num] = cur.lastrowid

    for fl_num, rnum, rname, dept, cat, svg_id, desc in rooms_data:
        if fl_num in floor_map:
            conn.execute(
                """INSERT OR IGNORE INTO rooms
                   (floor_id, room_number, room_name, department, category, svg_element_id, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (floor_map[fl_num], rnum, rname, dept, cat, svg_id, desc),
            )
    conn.commit()
    seed_navigation_graph(conn)
    conn.close()

    app = create_app("development")
    app.config["DATABASE_PATH"] = db_file
    with app.test_client() as client:
        yield client, db_file


def _room_id(db_file: Path, room_number: str) -> int:
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT id FROM rooms WHERE room_number = ?", (room_number,)).fetchone()
    conn.close()
    assert row is not None
    return row[0]


def test_geometric_turn_classification_svg_space():
    """Verify 2D SVG Y-down cross-product turn geometry."""
    def mk(x, y):
        return NavNode(1, 1, 0, "Ground", "corridor_waypoint", x, y)

    t_right, _ = _turn_direction(mk(0, 0), mk(100, 0), mk(100, 100))
    assert t_right == "right"

    t_left, _ = _turn_direction(mk(0, 0), mk(100, 0), mk(100, -100))
    assert t_left == "left"

    t_straight, _ = _turn_direction(mk(0, 0), mk(100, 0), mk(200, 0))
    assert t_straight == "straight"


def test_same_floor_directions_generated_from_graph(dir_client):
    """Same-floor route returns ordered coordinate-derived steps (start -> turns -> arrive)."""
    client, db_file = dir_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "114-SCADA")

    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    dirs = data["directions"]
    assert len(dirs) >= 4
    assert dirs[0]["action"] == "start"
    assert dirs[-1]["action"] == "arrive"
    for i, step in enumerate(dirs, start=1):
        assert step["step_number"] == i
        assert step["floor_name"] == "Ground Floor"


def test_multi_floor_directions_include_staircase_steps(dir_client):
    """Multi-floor route includes explicit staircase transition steps in directions."""
    client, db_file = dir_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "404")

    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    for rt in data["routes"]:
        stair_steps = [s for s in rt["directions"] if s["is_stair_transition"]]
        assert len(stair_steps) >= 3
        assert rt["directions"][0]["action"] == "start"
        assert rt["directions"][-1]["action"] == "arrive"


def test_directions_ui_and_overlay_features(dir_client):
    """Verify minimal below-the-map DIRECTIONS panel, staircase confirmation, arrows, and untouched SVGs."""
    client, _ = dir_client
    html = client.get("/navigate").data.decode("utf-8")
    for elem_id in (
        "map-viewport",
        "turn-by-turn-panel",
        "turn-by-turn-list",
        "floor-transition-banner",
        "floor-journey-indicator",
        "btn-prev-floor",
        "btn-next-floor",
        "btn-confirm-next-floor",
        "DIRECTIONS",
    ):
        assert elem_id in html, f"Missing {elem_id} in navigation.html"
    assert "panel-route-options" not in html
    assert "Campus Floor Map" not in html
    assert "nav-from-input" not in html
    assert "route-directions-card" not in html

    map_js = (BaseConfig.STATIC_FOLDER / "js" / "map.js").read_text(encoding="utf-8")
    assert "M -5 -4 L 5 0 L -5 4 z" in map_js
    assert "svg-marker-stair-pulse" in map_js
    assert "highlightRoutePoint" in map_js

    for filename, expected_hash in EXPECTED_SVG_HASHES.items():
        fp = BaseConfig.MAPS_FOLDER / filename
        assert hashlib.sha256(fp.read_bytes()).hexdigest() == expected_hash


def test_concise_directions_accuracy_and_simplified_route_summary(dir_client):
    """
    Verify concise step-by-step instructions across ground-to-ground (short/long),
    ground-to-first, multi-floor, and basement routes:
    - No raw node/stair IDs or SVG-unit measurements in step sentences
    - Geometric turns match actual Dijkstra path nodes
    - Staircase steps indicate manual landing confirmation
    - Route summary UI displays only Distance and Walking Time
    """
    import re
    client, db_file = dir_client

    raw_code_pattern = re.compile(
        r"(STAIR_CORE_|Corridor\s*@|SVG\s*units|\b[GF][1-3]?_[NS][EW]\b)",
        re.IGNORECASE,
    )

    test_pairs = [
        ("110", "111", 0),
        ("128", "114-SCADA", 0),
        ("128", "226", 1),
        ("226", "128", 1),
        ("128", "404", 3),
        ("Staff", "M-002", 0),
    ]

    for src, dst, min_stairs in test_pairs:
        r1 = _room_id(db_file, src)
        r2 = _room_id(db_file, dst)
        res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
        assert res.status_code == 200, f"Route failed for {src}->{dst}"
        data = res.get_json()
        dirs = data["directions"]

        assert dirs[0]["action"] == "start"
        assert dirs[0]["instruction"].startswith("Start at ")
        assert dirs[-1]["action"] == "arrive"
        assert dirs[-1]["instruction"].startswith("Arrive at ")

        stair_steps = [s for s in dirs if s["is_stair_transition"]]
        assert len(stair_steps) >= min_stairs

        for s in dirs:
            inst = s["instruction"]
            assert not raw_code_pattern.search(inst), (
                f"Technical token leaked into direction ({src}->{dst}): {inst}"
            )
            if s["is_stair_transition"]:
                assert s.get("requires_confirmation") is True
                assert "confirm" in inst.lower() and "landing" in inst.lower()

        nodes_list = [
            NavNode(
                id=n["id"], floor_id=n["floor_id"], floor_number=n["floor_number"],
                floor_name=n["floor_name"], node_type=n["node_type"],
                x_coord=n["x_coord"], y_coord=n["y_coord"],
                staircase_id=n.get("staircase_id"), stair_code=n.get("stair_code"),
            )
            for n in data["nodes"]
        ]
        expected_turn_count = 0
        for idx in range(1, len(nodes_list) - 1):
            p0, p1, p2 = nodes_list[idx - 1], nodes_list[idx], nodes_list[idx + 1]
            if p0.floor_id == p1.floor_id == p2.floor_id:
                t, _ = _turn_direction(p0, p1, p2)
                if t in ("left", "right", "u_turn"):
                    expected_turn_count += 1
        actual_turn_steps = [
            s for s in dirs
            if any(k in s["action"] for k in ("left", "right", "u_turn"))
        ]
        assert len(actual_turn_steps) == expected_turn_count, (
            f"Turn mismatch for {src}->{dst}: expected {expected_turn_count}, got {len(actual_turn_steps)}"
        )

    html = client.get("/navigate").data.decode("utf-8")
    assert "Floor Changes:" not in html
    assert "Path Summary:" not in html
    assert "route-choice-card__limitations" not in html
    assert "Staircases:" not in html
    assert "route-directions-card" not in html
    assert "DIRECTIONS" in html
    assert "turn-by-turn-list" in html
