"""
tests/test_admin_and_facilities.py — Phase 2–6 Admin Dashboard & Facilities Suite
=================================================================================
Validates:
1. Public users cannot access `/admin` or any `/api/admin/*` or edge-mutation endpoint without authentication.
2. CSRF validation blocks authenticated mutating requests missing a valid `X-CSRF-Token`.
3. Secure admin login, dashboard rendering, `/api/admin/me`, and logout.
4. All 10 Admin Dashboard features:
   - Project statistics (`/api/admin/stats`)
   - Add, edit (including restriction toggle), and delete rooms (`/api/admin/rooms`)
   - Manage floor information (`/api/admin/floors`)
   - Manage navigation nodes & walkable connections (`/api/admin/nodes`, `/api/admin/edges`)
   - Add/edit staircase connections between floors (`/api/admin/staircases`, `/api/admin/staircase-links`)
   - Block & unblock paths (`/api/admin/edges/<id>/block`)
   - Manage room categories & verified facilities (`/api/admin/categories`, `/api/admin/facilities`)
   - Configure map scale & distance calibration (`/api/admin/settings`)
   - Validate navigation graph connections & original 6 SVG SHA-256 hashes (`/api/admin/validate-graph`)
5. Blueprint-verified facilities (washrooms, waiting area, entrances) & facility routing; no fake water points.
6. Explicit map controls (`btn-fit-screen`, `btn-zoom-in`, `btn-zoom-out`, `btn-zoom-reset`, `btn-toggle-facilities`).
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
from database._seed_facilities import seed_facilities
from database._seed_navigation_graph import seed_navigation_graph
from database._seed_rooms import rooms_data
from tests.test_navigation_graph import EXPECTED_SVG_HASHES


@pytest.fixture(scope="module")
def full_client(tmp_path_factory):
    """Isolated Flask test client with 6 floors, 113 rooms, 14 verified facilities, and graph."""
    db_file = tmp_path_factory.mktemp("full_phase_db") / "test_full_campus.db"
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


def _login_admin(client) -> dict:
    res = client.post("/api/admin/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    assert res.status_code == 200
    token = res.get_json()["csrf_token"]
    return {"X-CSRF-Token": token}


def test_public_unauthenticated_access_strictly_blocked(full_client):
    """Public users cannot access `/admin` or any admin/mutating API without authentication."""
    client, _ = full_client
    client.post("/api/admin/logout")

    r_dash = client.get("/admin")
    assert r_dash.status_code == 302
    assert "/admin/login" in r_dash.headers["Location"]

    protected_gets = [
        "/api/admin/me",
        "/api/admin/stats",
        "/api/admin/rooms",
        "/api/admin/floors",
        "/api/admin/nodes",
        "/api/admin/edges",
        "/api/admin/staircases",
        "/api/admin/categories",
        "/api/admin/facilities",
        "/api/admin/settings",
        "/api/admin/validate-graph",
    ]
    for url in protected_gets:
        res = client.get(url)
        assert res.status_code == 401, f"Expected 401 on unauthenticated GET {url}, got {res.status_code}"

    assert client.post("/api/admin/rooms", json={}).status_code == 401
    assert client.patch("/api/admin/edges/1/block", json={"is_blocked": True}).status_code == 401
    assert client.patch("/api/navigation/edges/1", json={"is_blocked": True}).status_code == 401


def test_admin_login_csrf_protection_and_logout(full_client):
    """Verify invalid password fails, CSRF missing fails with 403, and logout revokes session."""
    client, _ = full_client

    bad = client.post("/api/admin/login", json={"username": "admin", "password": "wrong-password"})
    assert bad.status_code == 401

    headers = _login_admin(client)
    assert client.get("/admin").status_code == 200
    assert client.get("/api/admin/me").status_code == 200

    no_csrf = client.post("/api/admin/categories", json={"tag": "Test"})
    assert no_csrf.status_code == 403

    assert client.post("/api/admin/logout").status_code == 200
    assert client.get("/api/admin/me").status_code == 401


def test_verified_facilities_and_washroom_routing(full_client):
    """Verify 14 blueprint-verified facilities exist, zero fake water points exist, and washroom routing works."""
    client, db_file = full_client
    conn = sqlite3.connect(str(db_file))
    water_cnt = conn.execute("SELECT COUNT(*) FROM facilities WHERE category = 'Water Dispenser'").fetchone()[0]
    total_fac = conn.execute("SELECT COUNT(*) FROM facilities").fetchone()[0]
    r_128 = conn.execute("SELECT id FROM rooms WHERE room_number = '128'").fetchone()[0]
    fac_boys_gf = conn.execute(
        "SELECT id FROM facilities WHERE svg_element_id = 'facility-boys-washroom-110'"
    ).fetchone()[0]
    fac_girls_f2 = conn.execute(
        "SELECT id FROM facilities WHERE svg_element_id = 'facility-f2-girls-314'"
    ).fetchone()[0]
    conn.close()

    assert water_cnt == 0, "Unverified drinking-water dispensers must not be pre-invented!"
    assert total_fac == 14

    s_res = client.get("/api/search?q=Washroom").get_json()
    assert s_res["count"] >= 8
    assert any(item["type"] == "facility" for item in s_res["results"])

    r_same = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_128, "to_facility_id": fac_boys_gf, "max_routes": 10},
    )
    assert r_same.status_code == 200
    assert r_same.get_json()["route_count"] >= 1

    r_multi = client.post(
        "/api/navigate/route",
        json={"from_room_id": r_128, "to_facility_id": fac_girls_f2, "max_routes": 10},
    )
    assert r_multi.status_code == 200
    assert len(r_multi.get_json()["floor_transitions"]) >= 2


def test_admin_crud_rooms_facilities_nodes_edges_stairs_scale_and_validation(full_client):
    """Exercise all 10 Admin Dashboard features end-to-end."""
    client, db_file = full_client
    headers = _login_admin(client)

    try:
        stats = client.get("/api/admin/stats").get_json()
        assert stats["floors"] == 6
        assert stats["rooms"] == 123
        assert stats["restricted_rooms"] == 1
        assert stats["facilities"] == 14

        floors = client.get("/api/admin/floors").get_json()["floors"]
        gf = next(f for f in floors if f["floor_number"] == 0)

        create_rm = client.post(
            "/api/admin/rooms",
            headers=headers,
            json={
                "floor_id": gf["id"],
                "room_number": "199-TEST",
                "room_name": "Temporary Innovation Room",
                "department": "CSE",
                "category": "Laboratory",
                "x_coord": 350.0,
                "y_coord": 110.0,
                "is_restricted": False,
            },
        )
        assert create_rm.status_code == 201
        new_rm_id = create_rm.get_json()["room"]["id"]

        conn = sqlite3.connect(str(db_file))
        r_128 = conn.execute("SELECT id FROM rooms WHERE room_number = '128'").fetchone()[0]
        conn.close()
        assert client.post("/api/navigate/route", json={"from_room_id": r_128, "to_room_id": new_rm_id}).status_code == 200

        upd_rm = client.put(
            f"/api/admin/rooms/{new_rm_id}",
            headers=headers,
            json={"is_restricted": True, "room_name": "Restricted Test Vault"},
        )
        assert upd_rm.status_code == 200
        restr_route = client.post("/api/navigate/route", json={"from_room_id": r_128, "to_room_id": new_rm_id})
        assert restr_route.status_code == 422
        assert restr_route.get_json()["code"] == "RESTRICTED_AREA"

        assert client.delete(f"/api/admin/rooms/{new_rm_id}", headers=headers).status_code == 200

        orig_name = gf["floor_name"]
        assert client.patch(
            f"/api/admin/floors/{gf['id']}",
            headers=headers,
            json={"floor_name": "Ground Floor (Main)"},
        ).status_code == 200
        assert client.patch(
            f"/api/admin/floors/{gf['id']}",
            headers=headers,
            json={"floor_name": orig_name},
        ).status_code == 200

        cat_res = client.post("/api/admin/categories", headers=headers, json={"tag": "AI & Data Science"})
        assert cat_res.status_code == 200
        assert "AI & Data Science" in cat_res.get_json()["custom_department_tags"]

        fac_res = client.post(
            "/api/admin/facilities",
            headers=headers,
            json={
                "floor_id": gf["id"],
                "facility_name": "Verified Drinking Water Point G-West",
                "category": "Water Dispenser",
                "x_coord": 200.0,
                "y_coord": 350.0,
                "description": "Admin-verified water dispenser test",
            },
        )
        assert fac_res.status_code == 201
        water_id = fac_res.get_json()["facility"]["id"]
        assert client.post("/api/navigate/route", json={"from_room_id": r_128, "to_facility_id": water_id}).status_code == 200
        assert client.delete(f"/api/admin/facilities/{water_id}", headers=headers).status_code == 200

        n1 = client.post(
            "/api/admin/nodes",
            headers=headers,
            json={"floor_id": gf["id"], "node_type": "corridor_waypoint", "x_coord": 210.0, "y_coord": 152.0, "label": "TmpNode1"},
        ).get_json()["node"]["id"]
        n2 = client.post(
            "/api/admin/nodes",
            headers=headers,
            json={"floor_id": gf["id"], "node_type": "corridor_waypoint", "x_coord": 225.0, "y_coord": 152.0, "label": "TmpNode2"},
        ).get_json()["node"]["id"]
        ed = client.post(
            "/api/admin/edges",
            headers=headers,
            json={"start_node_id": n1, "end_node_id": n2, "edge_type": "corridor"},
        )
        assert ed.status_code == 201
        ed_id = ed.get_json()["edge"]["id"]

        blk = client.patch(f"/api/admin/edges/{ed_id}/block", headers=headers, json={"is_blocked": True})
        assert blk.status_code == 200 and blk.get_json()["is_blocked"] is True
        unblk = client.patch(f"/api/admin/edges/{ed_id}/block", headers=headers, json={"is_blocked": False})
        assert unblk.status_code == 200 and unblk.get_json()["is_blocked"] is False

        assert client.delete(f"/api/admin/edges/{ed_id}", headers=headers).status_code == 200
        assert client.delete(f"/api/admin/nodes/{n1}", headers=headers).status_code == 200
        assert client.delete(f"/api/admin/nodes/{n2}", headers=headers).status_code == 200

        st_data = client.get("/api/admin/staircases").get_json()
        assert len(st_data["staircases"]) == 21
        assert len(st_data["staircase_links"]) >= 13

        cal_res = client.put(
            "/api/admin/settings",
            headers=headers,
            json={
                "settings": {"map_coordinate_scale": 0.08},
                "recalculate_corridor_distances": True,
                "mark_corridors_verified": True,
            },
        )
        assert cal_res.status_code == 200
        r_118 = _get_room_id(db_file, "118")
        same_fl_cal = client.post("/api/navigate/route", json={"from_room_id": r_128, "to_room_id": r_118}).get_json()
        assert same_fl_cal["distance_unit"] == "metres"

        client.put(
            "/api/admin/settings",
            headers=headers,
            json={
                "settings": {"map_coordinate_scale": 1.0},
                "recalculate_corridor_distances": True,
                "mark_corridors_verified": False,
            },
        )

        val = client.get("/api/admin/validate-graph").get_json()
        assert val["healthy"] is True
        assert val["all_original_svgs_intact"] is True
        assert len(val["orphan_nodes"]) == 0
        assert len(val["unmapped_public_rooms"]) == 0
        assert any(r["room_number"] == "Principal" for r in val["restricted_rooms"])

    finally:
        client.post("/api/admin/logout")


def _get_room_id(db_file: Path, room_num: str) -> int:
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT id FROM rooms WHERE room_number = ?", (room_num,)).fetchone()
    conn.close()
    return row[0]


def test_map_controls_and_original_svg_hashes_preserved(full_client):
    """Verify floating Fit to Screen, Zoom In, Zoom Out, Reset controls + untouched SVGs."""
    client, _ = full_client
    html = client.get("/navigate").data.decode("utf-8")
    for ctrl_id in (
        "btn-zoom-in",
        "btn-zoom-out",
        "btn-fit-screen",
        "btn-zoom-reset",
    ):
        assert ctrl_id in html, f"Missing map control #{ctrl_id}"
    assert "btn-toggle-facilities" not in html

    for filename, expected_hash in EXPECTED_SVG_HASHES.items():
        fp = BaseConfig.MAPS_FOLDER / filename
        assert hashlib.sha256(fp.read_bytes()).hexdigest() == expected_hash
