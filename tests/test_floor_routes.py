"""
tests/test_floor_routes.py — Floor & Building API and Navigation Page Tests
===========================================================================
Validates:
- Floor and building REST endpoints (/api/buildings, /api/floors).
- Navigation page rendering (/navigate).
- Search endpoint (/api/search).
- Missing/invalid floor error handling (404s).
- Preservation of clean database (all test fixtures roll back or delete created test records).
"""

import pytest
from app import create_app
from database.db import execute_db, query_db
from database.init_db import init_database


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """Create Flask test client bound to a clean, isolated temporary SQLite database."""
    db_file = tmp_path_factory.mktemp("floor_routes_db") / "test_floor_routes.db"
    init_database(db_path=db_file, drop_existing=True)
    app = create_app("development")
    app.config["DATABASE_PATH"] = db_file
    with app.test_client() as test_client:
        yield test_client


def test_get_buildings_empty(client):
    """Verify /api/buildings returns 200 and empty list on clean database."""
    res = client.get("/api/buildings")
    assert res.status_code == 200
    data = res.get_json()
    assert data["count"] == 0
    assert data["buildings"] == []


def test_get_floors_empty(client):
    """Verify /api/floors returns 200 and empty list on clean database."""
    res = client.get("/api/floors")
    assert res.status_code == 200
    data = res.get_json()
    assert data["count"] == 0
    assert data["floors"] == []


def test_get_floor_not_found(client):
    """Verify requesting non-existent floor returns 404."""
    res = client.get("/api/floors/9999")
    assert res.status_code == 404
    data = res.get_json()
    assert "error" in data


def test_get_floor_rooms_not_found(client):
    """Verify requesting rooms for non-existent floor returns 404."""
    res = client.get("/api/floors/9999/rooms")
    assert res.status_code == 404
    data = res.get_json()
    assert "error" in data


def test_get_floor_facilities_not_found(client):
    """Verify requesting facilities for non-existent floor returns 404."""
    res = client.get("/api/floors/9999/facilities")
    assert res.status_code == 404
    data = res.get_json()
    assert "error" in data


def test_get_floor_map_not_found(client):
    """Verify requesting map for non-existent floor returns 404."""
    res = client.get("/api/floors/9999/map")
    assert res.status_code == 404
    data = res.get_json()
    assert "error" in data


def test_navigate_page_renders(client):
    """Verify /navigate endpoint renders minimal navigation.html with map viewer and DIRECTIONS."""
    res = client.get("/navigate")
    assert res.status_code == 200
    html = res.data.decode("utf-8")
    assert "DIRECTIONS" in html
    assert "Campus Floor Map" not in html
    assert "nav-from-input" not in html
    assert "map-viewport" in html
    assert "map.js" in html
    assert "CampusMapViewer" in html


def test_search_empty_query(client):
    """Verify /api/search with empty query returns empty list."""
    res = client.get("/api/search")
    assert res.status_code == 200
    data = res.get_json()
    assert data["count"] == 0
    assert data["results"] == []


def test_floor_lifecycle_and_endpoints(client):
    """
    Test creating a temporary building, floor, room, and facility,
    verifying all GET endpoints return expected structure, and cleaning up.
    """
    with client.application.app_context():
        b_id, _ = execute_db(
            "INSERT INTO buildings (building_code, building_name, description) VALUES (?, ?, ?)",
            ("TEST_BLDG", "Test Engineering Center", "Temporary test building")
        )

        f_id, _ = execute_db(
            "INSERT INTO floors (building_id, floor_number, floor_name) VALUES (?, ?, ?)",
            (b_id, 0, "Ground Floor")
        )

        execute_db(
            """INSERT INTO rooms (floor_id, room_number, room_name, department, category, svg_element_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (f_id, "G-01", "Robotics Lab", "Robotics", "Laboratory", "room_g01")
        )

        execute_db(
            """INSERT INTO facilities (floor_id, facility_name, category, svg_element_id)
               VALUES (?, ?, ?, ?)""",
            (f_id, "Main Entrance", "Help Desk / Reception", "fac_entrance")
        )

    try:
        res = client.get("/api/buildings")
        assert res.status_code == 200
        buildings = res.get_json()["buildings"]
        assert any(b["id"] == b_id and b["building_code"] == "TEST_BLDG" for b in buildings)

        res = client.get(f"/api/buildings/{b_id}/floors")
        assert res.status_code == 200
        floors = res.get_json()["floors"]
        assert len(floors) == 1
        assert floors[0]["floor_name"] == "Ground Floor"

        res = client.get(f"/api/floors?building_id={b_id}")
        assert res.status_code == 200
        assert len(res.get_json()["floors"]) == 1

        res = client.get(f"/api/floors/{f_id}")
        assert res.status_code == 200
        floor_meta = res.get_json()
        assert floor_meta["room_count"] == 1
        assert floor_meta["facility_count"] == 1

        res = client.get(f"/api/floors/{f_id}/rooms")
        assert res.status_code == 200
        rooms = res.get_json()["rooms"]
        assert len(rooms) == 1
        assert rooms[0]["room_number"] == "G-01"
        assert rooms[0]["svg_element_id"] == "room_g01"

        res = client.get(f"/api/floors/{f_id}/facilities")
        assert res.status_code == 200
        facilities = res.get_json()["facilities"]
        assert len(facilities) == 1
        assert facilities[0]["facility_name"] == "Main Entrance"

        res = client.get("/api/search?q=Robotics")
        assert res.status_code == 200
        results = res.get_json()["results"]
        assert len(results) >= 1
        assert any(r["room_number"] == "G-01" for r in results if r["type"] == "room")

        res = client.get(f"/api/floors/{f_id}/map")
        assert res.status_code == 404
        assert "No floor plan assigned" in res.get_json()["error"]

    finally:
        with client.application.app_context():
            execute_db("DELETE FROM buildings WHERE id = ?", (b_id,))

    with client.application.app_context():
        assert query_db("SELECT COUNT(*) AS c FROM buildings", one=True)["c"] == 0
        assert query_db("SELECT COUNT(*) AS c FROM floors", one=True)["c"] == 0
        assert query_db("SELECT COUNT(*) AS c FROM rooms", one=True)["c"] == 0
        assert query_db("SELECT COUNT(*) AS c FROM facilities", one=True)["c"] == 0
