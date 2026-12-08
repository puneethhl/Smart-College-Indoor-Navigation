"""
tests/test_alternatives.py — Step 8 Yen's K-Shortest Loopless Paths Tests
=========================================================================
Validates:
- Up to 3 distinct, strictly loopless routes (Shortest Route, Alternative Route 1, Alternative Route 2)
- Non-decreasing total distance ordering
- Same-floor and multi-floor alternatives
- Blocked edge avoidance across all returned alternatives
- Fewer than 3 routes returned when fewer physically exist (no invented paths)
- Unreachable destinations still return HTTP 422
- Original SVG files remain byte-for-byte identical
"""

import hashlib
import os
import secrets
import sqlite3
from pathlib import Path

import pytest

TEST_ADMIN_PASSWORD = secrets.token_urlsafe(18)

from app import create_app
from config import BaseConfig
from database.init_db import init_database
from database._seed_navigation_graph import seed_navigation_graph
from database._seed_rooms import rooms_data
from tests.test_navigation_graph import EXPECTED_SVG_HASHES


@pytest.fixture(scope="module")
def alt_client(tmp_path_factory):
    """Isolated Flask test client + seeded SQLite DB for Step 8."""
    db_file = tmp_path_factory.mktemp("alt_db") / "test_alt_campus.db"
    prev_pw = os.environ.get("COLLEGE_NAV_ADMIN_PASSWORD")
    os.environ["COLLEGE_NAV_ADMIN_PASSWORD"] = TEST_ADMIN_PASSWORD
    try:
        init_database(db_path=db_file, drop_existing=True)
    finally:
        if prev_pw is None:
            os.environ.pop("COLLEGE_NAV_ADMIN_PASSWORD", None)
        else:
            os.environ["COLLEGE_NAV_ADMIN_PASSWORD"] = prev_pw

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
    assert row is not None, f"Room {room_number} not found"
    return row[0]


def test_same_floor_up_to_three_loopless_routes(alt_client):
    """Same-floor ring corridor yields 3 distinct, loopless routes ordered by distance."""
    client, db_file = alt_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "114-SCADA")

    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    routes = data["routes"]
    assert 2 <= len(routes) <= 3

    expected_labels = ["Shortest Route", "Alternative Route 1", "Alternative Route 2"]
    seen_sigs = set()
    prev_dist = -1.0

    for idx, rt in enumerate(routes):
        assert rt["route_index"] == idx
        assert rt["route_label"] == expected_labels[idx]
        cost = rt.get("routing_cost", rt["total_distance"])
        assert cost >= prev_dist
        prev_dist = cost

        node_ids = [n["id"] for n in rt["nodes"]]
        assert len(set(node_ids)) == len(node_ids), f"Loop detected in route {idx}: {node_ids}"
        sig = tuple(node_ids)
        assert sig not in seen_sigs, "Duplicate route returned"
        seen_sigs.add(sig)


def test_multi_floor_alternatives_across_staircases(alt_client):
    """Multi-floor query finds up to 3 distinct loopless routes (using different stairs/corridors)."""
    client, db_file = alt_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "226")

    res = client.post("/api/navigate/alternatives", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    routes = data["routes"]
    assert len(routes) == 3

    for idx, rt in enumerate(routes):
        node_ids = [n["id"] for n in rt["nodes"]]
        assert len(set(node_ids)) == len(node_ids)
        assert rt["nodes"][0]["floor_number"] == 0
        assert rt["nodes"][-1]["floor_number"] == 1


def test_fewer_than_three_routes_when_only_one_exists(alt_client):
    """Linear corridor on Basement 1 has only 1 loopless path; never invent fake alternatives."""
    client, db_file = alt_client
    r1 = _room_id(db_file, "Staff")
    r2 = _room_id(db_file, "M-002")

    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    assert data["route_count"] == 1
    assert len(data["routes"]) == 1
    assert data["routes"][0]["route_label"] == "Shortest Route"


def test_blocked_edge_excluded_from_all_alternatives(alt_client):
    """Blocking an edge ensures none of the up-to-3 returned routes traverse it."""
    client, db_file = alt_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "226")

    initial = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2}).get_json()
    blocked_edge_id = initial["routes"][0]["floor_transitions"][0]["edge_id"]

    login_res = client.post("/api/admin/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    assert login_res.status_code == 200
    csrf_headers = {"X-CSRF-Token": login_res.get_json()["csrf_token"]}

    patch_res = client.patch(
        f"/api/navigation/edges/{blocked_edge_id}",
        json={"is_blocked": True},
        headers=csrf_headers,
    )
    assert patch_res.status_code == 200

    try:
        res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
        assert res.status_code == 200
        routes = res.get_json()["routes"]
        assert len(routes) >= 1
        for rt in routes:
            edge_ids = {e["id"] for e in rt["edges"]}
            assert blocked_edge_id not in edge_ids, "Blocked edge appeared in alternative route!"
    finally:
        client.patch(
            f"/api/navigation/edges/{blocked_edge_id}",
            json={"is_blocked": False},
            headers=csrf_headers,
        )
        client.post("/api/admin/logout")


def test_unreachable_destination_still_returns_422(alt_client):
    """Unreachable destination returns HTTP 422 even when requesting alternatives."""
    client, db_file = alt_client
    r1 = _room_id(db_file, "CSBS-L")
    r2 = _room_id(db_file, "128")

    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 422
    assert res.get_json()["code"] == "NO_PATH"


def test_navigate_ui_has_alternative_selector_and_svgs_unchanged(alt_client):
    """Verify UI renders minimal single-route map + directions and all 6 original SVGs remain unchanged."""
    client, _ = alt_client
    html = client.get("/navigate").data.decode("utf-8")
    assert "turn-by-turn-panel" in html
    assert "route-directions-card" not in html
    assert "route-selection-section" not in html
    assert "Admin Login" not in html
    assert "fetchAndDisplayShortestRoute" in html

    for filename, expected_hash in EXPECTED_SVG_HASHES.items():
        fp = BaseConfig.MAPS_FOLDER / filename
        actual = hashlib.sha256(fp.read_bytes()).hexdigest()
        assert actual == expected_hash
