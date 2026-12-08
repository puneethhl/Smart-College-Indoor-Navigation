"""
tests/test_qa_audit.py — Final QA Regression Suite
===================================================
Covers:
- Bidirectional route symmetry (distance & alternative route counts match A<->B)
- HTTP security headers (X-Content-Type-Options, X-Frame-Options, Referrer-Policy)
- Cache-Control: no-store on /admin and /api/admin/*
- NaN / Infinity / malformed numeric input rejection (HTTP 400, never 500)
- Duplicate room / floor / staircase constraint handling (HTTP 409)
- CSRF-protected POST /admin/logout
"""

import os
import secrets
import sqlite3
import pytest

TEST_ADMIN_PASSWORD = secrets.token_urlsafe(18)

from app import create_app
from database.init_db import init_database
from database._seed_facilities import seed_facilities
from database._seed_navigation_graph import seed_navigation_graph
from database._seed_rooms import rooms_data


@pytest.fixture(scope="module")
def qa_client(tmp_path_factory):
    """Isolated Flask test client + fully seeded QA database."""
    db_file = tmp_path_factory.mktemp("qa_db") / "test_qa_campus.db"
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
            is_rest = 1 if (fl_num == 0 and rnum == "Principal") else 0
            conn.execute(
                """INSERT OR IGNORE INTO rooms
                   (floor_id, room_number, room_name, department, category, svg_element_id, is_restricted, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (floor_map[fl_num], rnum, rname, dept, cat, svg_id, is_rest, desc),
            )
    conn.commit()
    seed_facilities(conn)
    seed_navigation_graph(conn)
    conn.close()

    app = create_app("development")
    app.config["DATABASE_PATH"] = db_file
    with app.test_client() as client:
        yield client, db_file


def test_bidirectional_route_symmetry(qa_client):
    """Route calculation works identically in both directions (A->B and B->A)."""
    client, db_file = qa_client
    conn = sqlite3.connect(str(db_file))
    rm = {r[0]: r[1] for r in conn.execute("SELECT room_number, id FROM rooms").fetchall()}
    conn.close()

    pairs = [
        ("128", "132"),
        ("M-008", "128"),
        ("223-O", "128"),
        ("M-002", "404"),
        ("319", "Airavath"),
    ]
    for a, b in pairs:
        res_ab = client.post("/api/navigate/route", json={"from_room_id": rm[a], "to_room_id": rm[b], "max_routes": 15})
        res_ba = client.post("/api/navigate/route", json={"from_room_id": rm[b], "to_room_id": rm[a], "max_routes": 15})
        assert res_ab.status_code == 200 and res_ba.status_code == 200
        dab, dba = res_ab.get_json(), res_ba.get_json()
        assert abs(dab["total_distance"] - dba["total_distance"]) < 0.05
        assert dab["route_count"] == dba["route_count"]


def test_security_headers_and_admin_no_store(qa_client):
    """Verify security headers on public pages and Cache-Control: no-store on admin routes."""
    client, _ = qa_client
    nav = client.get("/navigate")
    assert nav.headers.get("X-Content-Type-Options") == "nosniff"
    assert nav.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert nav.headers.get("Referrer-Policy")

    login_res = client.post("/api/admin/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    assert login_res.status_code == 200
    adm = client.get("/admin")
    assert "no-store" in adm.headers.get("Cache-Control", "")
    client.post("/api/admin/logout")


def test_nan_infinity_malformed_and_duplicate_input_validation(qa_client):
    """Verify malformed, NaN/Inf, and duplicate inputs return 400/409 JSON (never 500)."""
    client, db_file = qa_client
    login_res = client.post("/api/admin/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    headers = {"X-CSRF-Token": login_res.get_json()["csrf_token"]}

    try:
        floors = client.get("/api/admin/floors").get_json()["floors"]
        gf_id = next(f["id"] for f in floors if f["floor_number"] == 0)

        conn = sqlite3.connect(str(db_file))
        r_128_id = conn.execute("SELECT id FROM rooms WHERE room_number = '128'").fetchone()[0]
        conn.close()

        bad_requests = [
            ("POST", "/api/admin/rooms", {"floor_id": "abc", "room_number": "X1", "room_name": "T"}),
            ("POST", "/api/admin/rooms", {"floor_id": gf_id, "room_number": "X2", "room_name": "T", "x_coord": "nan", "y_coord": 10}),
            ("POST", "/api/admin/nodes", {"floor_id": gf_id, "node_type": "corridor_waypoint", "x_coord": "inf", "y_coord": 10}),
            ("POST", "/api/admin/edges", {"start_node_id": "bad", "end_node_id": 2}),
            ("POST", "/api/admin/edges", {"start_node_id": 1, "end_node_id": 2, "distance_metres": "nan"}),
            ("PATCH", "/api/navigation/edges/1", {"distance_metres": "nan"}),
            ("POST", "/api/admin/facilities", {"floor_id": gf_id, "facility_name": "F", "category": "Other", "x_coord": "nan", "y_coord": 10}),
            ("PUT", "/api/admin/settings", {"settings": {"map_coordinate_scale": "nan"}}),
            ("PUT", "/api/admin/settings", {"settings": {"map_coordinate_scale": "abc"}}),
        ]
        for method, url, body in bad_requests:
            resp = getattr(client, method.lower())(url, headers=headers, json=body)
            assert resp.status_code == 400, f"Expected 400 for {method} {url} {body}, got {resp.status_code}"

        assert client.put(f"/api/admin/rooms/{r_128_id}", headers=headers, json={"room_number": "132"}).status_code == 409
        assert client.post("/api/admin/floors", headers=headers, json={"building_id": 1, "floor_number": 0, "floor_name": "Dup"}).status_code == 409
        assert client.post("/api/admin/staircases", headers=headers, json={"stair_code": "STAIR_CORE_NE", "floor_id": gf_id, "x_coord": 10, "y_coord": 10}).status_code == 409

        assert client.get("/admin/logout").status_code == 405
        assert client.post("/admin/logout").status_code == 403
        assert client.post("/admin/logout", data={"csrf_token": headers["X-CSRF-Token"]}).status_code == 302
    finally:
        client.post("/api/admin/logout")


def test_ground_floor_updated_room_names_and_routing(qa_client):
    """Verify Samalochana Sambagana, Account Section (110), Admission/Scholorship Section (111), and Department of Humanities."""
    client, db_file = qa_client
    expected = [
        ("Somalocha", "Samalochana Sambagana"),
        ("110", "Account Section"),
        ("111", "Admission/Scholorship Section"),
        ("Humanities", "Department of Humanities"),
    ]
    ids = []
    for rnum, rname in expected:
        res = client.get(f"/api/search?q={rname}")
        assert res.status_code == 200
        matches = [r for r in res.get_json()["results"] if r["type"] == "room" and r["room_number"] == rnum and r["room_name"] == rname]
        assert len(matches) == 1, f"Search failed for {rnum} -> {rname}"
        ids.append(matches[0]["id"])

    for src_id, dst_id in [(ids[0], ids[2]), (ids[1], ids[3]), (ids[3], ids[0])]:
        rt = client.post("/api/navigate/route", json={"from_room_id": src_id, "to_room_id": dst_id, "max_routes": 5})
        assert rt.status_code == 200
        assert rt.get_json()["route_count"] >= 1
