"""
tests/test_complete_improvements.py — Complete Navigation & Map Improvements Suite
==================================================================================
Covers all 26 test scenarios from Part 12:
1. All six floor maps load properly + SHA-256 byte-for-byte integrity
2. Room-number visibility CSS targets both <text> and <tspan> with paint-order & white contrast
3. Principal's Chamber restricted in DB, Dijkstra, and all Yen's alternative routes
4. Nearby Ground Floor rooms (128, 138, 136, 132) remain reachable without transiting Principal's Chamber
5. Unverified staircases (NW/SW/SE above F1, and B2) excluded from confirmed public routes
6. Beyond-3 alternative routes returned when available, strictly loopless, non-duplicate, with exact `is_exhaustive`
7. Route selection metadata, honest SVG units vs metres, estimated walking time, and clear admin fallback message
8. Map auto-fit (`fitToScreen`), resize observer, pan clamping, and controlled Ctrl+wheel zoom guard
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
from navigation.dijkstra import NO_ACCESSIBLE_ROUTE_MSG
from tests.test_navigation_graph import EXPECTED_SVG_HASHES


@pytest.fixture(scope="module")
def imp_client(tmp_path_factory):
    """Isolated Flask test client + freshly seeded SQLite DB."""
    db_file = tmp_path_factory.mktemp("imp_db") / "test_improvements.db"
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
            is_rest = 1 if (fl_num == 0 and rnum == "Principal") else 0
            conn.execute(
                """INSERT OR IGNORE INTO rooms
                   (floor_id, room_number, room_name, department, category, svg_element_id, description, is_restricted)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (floor_map[fl_num], rnum, rname, dept, cat, svg_id, desc, is_rest),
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


def test_original_six_svgs_byte_identical():
    """Part 1 & 12: Verify all 6 original SVG maps match exact SHA-256 hashes."""
    for filename, expected_hash in EXPECTED_SVG_HASHES.items():
        fp = BaseConfig.MAPS_FOLDER / filename
        assert fp.exists(), f"Missing SVG file: {fp}"
        actual = hashlib.sha256(fp.read_bytes()).hexdigest()
        assert actual == expected_hash, f"Original SVG modified: {filename}"


def test_room_number_visibility_css_includes_tspan():
    """Part 2 & 12: Verify CSS applies bright white fill, bold weight, and paint-order stroke to <tspan>."""
    css = (BaseConfig.STATIC_FOLDER / "css" / "style.css").read_text(encoding="utf-8")
    assert "#original-svg-content text,\n#original-svg-content tspan" in css or "#original-svg-content tspan" in css
    assert "paint-order: stroke fill" in css
    assert "fill: #FFFFFF !important;" in css
    assert "font-weight: 700" in css


def test_principals_chamber_marked_restricted_in_db_and_apis(imp_client):
    """Part 3: Principal's Chamber is marked restricted in rooms, nodes, floor rooms API, and search API."""
    client, db_file = imp_client
    conn = sqlite3.connect(str(db_file))
    room_row = conn.execute(
        "SELECT id, is_restricted, floor_id FROM rooms WHERE room_number = 'Principal'"
    ).fetchone()
    assert room_row is not None
    principal_id, is_restricted, gf_id = room_row
    assert is_restricted == 1

    restricted_nodes = conn.execute(
        "SELECT id, node_type, label FROM navigation_nodes WHERE is_restricted = 1"
    ).fetchall()
    conn.close()
    assert len(restricted_nodes) >= 3
    labels = {r[2] for r in restricted_nodes}
    assert "Corridor @ Principal" in labels

    rooms_res = client.get(f"/api/floors/{gf_id}/rooms").get_json()["rooms"]
    p_api = next((r for r in rooms_res if r["id"] == principal_id), None)
    assert p_api is not None
    assert p_api["is_restricted"] is True

    s_res = client.get("/api/search?q=Principal").get_json()["results"]
    assert any(r["id"] == principal_id and r["is_restricted"] is True for r in s_res)


def test_direct_routing_to_or_from_principals_chamber_blocked(imp_client):
    """Part 3 & 4: Direct public routing from/to Principal's Chamber returns 422 with clear admin message."""
    client, db_file = imp_client
    r_principal = _room_id(db_file, "Principal")
    r_128 = _room_id(db_file, "128")

    for payload in (
        {"from_room_id": r_principal, "to_room_id": r_128, "max_routes": 15},
        {"from_room_id": r_128, "to_room_id": r_principal, "max_routes": 15},
    ):
        res = client.post("/api/navigate/route", json=payload)
        assert res.status_code == 422
        data = res.get_json()
        assert data["code"] == "RESTRICTED_AREA"
        assert data["user_message"] == NO_ACCESSIBLE_ROUTE_MSG


def test_public_routes_never_transit_principals_chamber_and_nearby_rooms_work(imp_client):
    """Part 3 & 12: Routes between rooms flanking Principal's Chamber (128->132, 138->136) never transit it."""
    client, db_file = imp_client
    conn = sqlite3.connect(str(db_file))
    restricted_node_ids = {
        r[0] for r in conn.execute("SELECT id FROM navigation_nodes WHERE is_restricted = 1").fetchall()
    }
    conn.close()

    pairs = [("128", "132"), ("138", "136"), ("127", "Somalocha"), ("126", "President")]
    for src_num, dst_num in pairs:
        r_src = _room_id(db_file, src_num)
        r_dst = _room_id(db_file, dst_num)
        res = client.post(
            "/api/navigate/route",
            json={"from_room_id": r_src, "to_room_id": r_dst, "max_routes": 25},
        )
        assert res.status_code == 200, f"Nearby rooms {src_num}->{dst_num} became unreachable!"
        data = res.get_json()
        assert data["route_count"] >= 1
        for rt in data["routes"]:
            used_node_ids = {n["id"] for n in rt["nodes"]}
            assert used_node_ids.isdisjoint(restricted_node_ids), (
                f"Route {rt['route_label']} between {src_num} and {dst_num} transited restricted node!"
            )
            for n in rt["nodes"]:
                if n["floor_number"] == 0:
                    assert not (483.2 <= n["x_coord"] <= 641.8 and n["y_coord"] < 200.0)


def test_beyond_three_alternative_routes_and_exhaustiveness_flag(imp_client):
    """Part 4 & 12: Multi-floor route search finds >3 valid loopless routes and reports exact exhaustiveness."""
    client, db_file = imp_client
    r_128 = _room_id(db_file, "128")
    r_226 = _room_id(db_file, "226")

    res_many = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_128, "to_room_id": r_226, "max_routes": 15},
    )
    assert res_many.status_code == 200
    data_many = res_many.get_json()
    assert data_many["route_count"] > 3
    seen_sigs = set()
    prev_dist = -1.0
    for idx, rt in enumerate(data_many["routes"]):
        assert rt["route_number"] == idx + 1
        cost = rt.get("routing_cost", rt["total_distance"])
        assert cost >= prev_dist
        prev_dist = cost
        ids = [n["id"] for n in rt["nodes"]]
        assert len(set(ids)) == len(ids), "Loop detected in alternative route"
        sig = tuple(ids)
        assert sig not in seen_sigs, "Duplicate route returned"
        seen_sigs.add(sig)

    res_capped = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_128, "to_room_id": r_226, "max_routes": 1},
    ).get_json()
    assert res_capped["route_count"] == 1
    assert res_capped["is_exhaustive"] is False
    assert res_capped["has_more_routes"] is True

    r_staff = _room_id(db_file, "Staff")
    r_m002 = _room_id(db_file, "M-002")
    res_single = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_staff, "to_room_id": r_m002, "max_routes": 15},
    ).get_json()
    assert res_single["route_count"] == 1
    assert res_single["is_exhaustive"] is True
    assert res_single["has_more_routes"] is False


def test_unverified_upper_staircases_excluded_from_public_routes(imp_client):
    """Part 7 & 12: Any staircase connection marked connection_verified=0 is strictly excluded from public routes."""
    client, db_file = imp_client
    r_210 = _room_id(db_file, "210")
    r_410 = _room_id(db_file, "410")

    base = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_210, "to_room_id": r_410, "max_routes": 1},
    )
    assert base.status_code == 200
    base_data = base.get_json()
    assert all(tr["connection_verified"] is True for tr in base_data["floor_transitions"])
    assert base_data["floor_transitions"][0]["stair_code"] == "STAIR_CORE_SW"
    sw_edge_id = base_data["floor_transitions"][0]["edge_id"]

    conn = sqlite3.connect(str(db_file))
    conn.execute("UPDATE navigation_edges SET connection_verified = 0 WHERE id = ?;", (sw_edge_id,))
    conn.commit()
    try:
        rerouted = client.post(
            "/api/navigate/route",
            json={"from_room_id": r_210, "to_room_id": r_410, "max_routes": 5},
        )
        assert rerouted.status_code == 200
        for rt in rerouted.get_json()["routes"]:
            for tr in rt["floor_transitions"]:
                assert tr["connection_verified"] is True
                assert tr["edge_id"] != sw_edge_id
    finally:
        conn.execute("UPDATE navigation_edges SET connection_verified = 1 WHERE id = ?;", (sw_edge_id,))
        conn.commit()
        conn.close()


def test_honest_svg_units_and_estimated_walking_time_disclosures(imp_client):
    """
    Physical calibration & honest stair disclosures:
    - Same-floor routes report calibrated metres rounded to 1 decimal place (no SVG-unit text).
    - Multi-floor routes with uncalibrated staircases report calibrated corridor metres
      explicitly marked approximate (never silently adding nominal 100 SVG units as metres).
    - Reference 40 m horizontal and 30 m vertical corridor spans calibrate accurately.
    """
    from navigation.calibration import calibrated_horizontal_distance, FLOOR_CALIBRATION

    assert abs(calibrated_horizontal_distance(0, (200.0, 152.0), (928.0, 152.0)) - 40.0) < 0.05
    assert abs(calibrated_horizontal_distance(0, (200.0, 152.0), (200.0, 657.0)) - 30.0) < 0.05
    assert abs(calibrated_horizontal_distance(1, (196.0, 164.0), (925.0, 164.0)) - 40.0) < 0.05
    assert abs(calibrated_horizontal_distance(1, (196.0, 164.0), (196.0, 668.0)) - 30.0) < 0.05
    assert abs(calibrated_horizontal_distance(2, (197.0, 163.0), (927.1, 163.0)) - 40.0) < 0.05
    assert abs(calibrated_horizontal_distance(2, (197.0, 163.0), (197.0, 671.0)) - 30.0) < 0.05
    assert abs(calibrated_horizontal_distance(3, (190.0, 163.0), (927.0, 163.0)) - 40.0) < 0.05
    assert abs(calibrated_horizontal_distance(3, (190.0, 163.0), (190.0, 668.0)) - 30.0) < 0.05
    assert len(FLOOR_CALIBRATION) == 6

    client, db_file = imp_client
    r_128 = _room_id(db_file, "128")
    r_114 = _room_id(db_file, "114-SCADA")
    same_fl = client.post("/api/navigate/route", json={"from_room_id": r_128, "to_room_id": r_114, "max_routes": 1})
    assert same_fl.status_code == 200
    sf_data = same_fl.get_json()
    assert sf_data["is_calibrated"] is True
    assert sf_data["horizontal_calibrated"] is True
    assert sf_data["has_uncalibrated_segments"] is False
    assert sf_data["distance_unit"] == "metres"
    assert sf_data["distance_display"].endswith(" m")
    assert "SVG" not in sf_data["distance_display"]
    assert 50.0 <= sf_data["total_distance"] <= 130.0

    r_226 = _room_id(db_file, "226")
    res = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_128, "to_room_id": r_226, "max_routes": 5},
    )
    assert res.status_code == 200
    data = res.get_json()
    for rt in data["routes"]:
        assert rt["horizontal_calibrated"] is True
        assert rt["is_calibrated"] is False
        assert rt["has_uncalibrated_segments"] is True
        assert rt["unverified_stair_count"] >= 1
        assert rt["distance_unit"] == "metres"
        assert "approx., stairs uncalibrated" in rt["distance_display"]
        assert "SVG" not in rt["distance_display"]
        assert "Estimated" in rt["estimated_walking_time_display"]
        assert rt["estimated_walking_time_seconds"] > 0
        assert rt["corridor_summary"]
        assert isinstance(rt["limitations"], list) and len(rt["limitations"]) >= 1
    assert 15.0 <= data["routes"][0]["total_distance"] <= 35.0


def test_no_accessible_route_returns_exact_user_message(imp_client):
    """Part 4: Unreachable destination returns exact administrative assistance message."""
    client, db_file = imp_client
    r_b2 = _room_id(db_file, "CSBS-L")
    r_gf = _room_id(db_file, "128")
    res = client.post("/api/navigate/route", json={"from_room_id": r_b2, "to_room_id": r_gf, "max_routes": 15})
    assert res.status_code == 422
    data = res.get_json()
    assert data["user_message"] == "No accessible route is currently available. Please contact the campus administration."


def test_ui_route_selection_multifloor_controls_and_map_zoom_guards(imp_client):
    """Parts 5, 6, 7, 9, 10, 11: Verify minimal map UI elements and controlled zoom/fit implementation."""
    client, _ = imp_client
    html = client.get("/navigate").data.decode("utf-8")
    for required_id in (
        "btn-prev-floor",
        "btn-confirm-next-floor",
        "selected-room-restricted-badge",
        "turn-by-turn-panel",
        "turn-by-turn-list",
    ):
        assert required_id in html, f"Missing UI element #{required_id}"
    assert "route-selection-section" not in html
    assert "route-cards-grid" not in html
    assert "nav-from-input" not in html
    assert "Campus Floor Map" not in html
    assert "Admin Login" not in html

    map_js = (BaseConfig.STATIC_FOLDER / "js" / "map.js").read_text(encoding="utf-8")
    assert "fitToScreen()" in map_js
    assert "ResizeObserver" in map_js
    assert "_clampPan()" in map_js
    assert "e.ctrlKey || e.metaKey" in map_js
    assert "activeTouchPointers" in map_js
