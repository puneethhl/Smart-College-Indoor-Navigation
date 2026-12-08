"""
tests/test_navigation_graph.py — Step 6 & Step 7 Navigation Graph & Dijkstra Tests
==================================================================================
Tests all requirements from Part 10 using an isolated temporary SQLite database
so the production `campus.db` is never altered by test runs.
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
from navigation.dijkstra import find_shortest_path
from navigation.graph import load_navigation_graph


EXPECTED_SVG_HASHES = {
    "basement2 (Underground 2).svg": "be7681b7da7c2ec468f5d009c6639af4d5f3469ec49ea5bafd877bf0b0016ece",
    "basement1 (Underground 1).svg": "8094417966b747ab76ae56fb72d464fcc83bdea24ab81b73dd49c7ccbf51b596",
    "ground_floor.svg":              "5124bbc5f0863c188e6e972318f78ec36da25260752f1cf261d6c66edc702787",
    "first_floor.svg":               "c99bdc847707eabf21ed2cec79341c02b4656a008069684922fa0dc4304a395a",
    "second_floor.svg":              "ebc26332c9eef02200922f828170550a62e3aae4fa01f446274bc8865961c0ae",
    "third_floor_plan.svg":          "485489210c3d75a3cdbc62ee217bda610742f4fe08096eec7dbc391de9e6c18b",
}


@pytest.fixture(scope="module")
def nav_client(tmp_path_factory):
    """Create an isolated app + seeded SQLite database for Step 6 & 7 tests."""
    db_file = tmp_path_factory.mktemp("nav_db") / "test_campus.db"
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


def test_original_svgs_unchanged():
    """Test 2 & 11: Verify all 6 original SVG files match their SHA-256 hashes byte-for-byte."""
    maps_dir = BaseConfig.MAPS_FOLDER
    for filename, expected_hash in EXPECTED_SVG_HASHES.items():
        fp = maps_dir / filename
        assert fp.exists(), f"Missing original SVG: {fp}"
        actual = hashlib.sha256(fp.read_bytes()).hexdigest()
        assert actual == expected_hash, f"SVG modified: {filename}"


def test_all_six_floor_maps_and_rooms_load(nav_client):
    """Test 1 & 3: All 6 floor SVGs load (HTTP 200) and all 113 rooms have mapped door coordinates."""
    client, _ = nav_client
    res = client.get("/api/floors")
    assert res.status_code == 200
    floors = res.get_json()["floors"]
    assert len(floors) == 6

    total_rooms = 0
    for f in floors:
        m = client.get(f"/api/floors/{f['id']}/map")
        assert m.status_code == 200
        assert b"<svg" in m.data

        r_res = client.get(f"/api/floors/{f['id']}/rooms")
        assert r_res.status_code == 200
        rooms = r_res.get_json()["rooms"]
        total_rooms += len(rooms)
        for rm in rooms:
            assert rm["doors"], f"Room {rm['room_number']} missing SVG door anchor"

    assert total_rooms == 123


def test_search_populates_from_and_to_from_sqlite(nav_client):
    """Test 4 & 12: Search dynamically queries SQLite and returns room & floor metadata."""
    client, _ = nav_client
    res = client.get("/api/search?q=Pichai")
    assert res.status_code == 200
    results = res.get_json()["results"]
    assert len(results) == 1
    assert results[0]["room_number"] == "404"
    assert results[0]["floor_name"] == "Third Floor"


def test_same_floor_shortest_path(nav_client):
    """Test 5: Same-floor Dijkstra shortest path on Ground Floor."""
    client, db_file = nav_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "114-SCADA")
    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    assert data["total_distance"] > 0
    assert len(data["floors_involved"]) == 1
    assert data["floors_involved"][0]["short_label"] == "G"
    assert data["floor_transitions"] == []
    assert data["nodes"][0]["room_id"] == r1
    assert data["nodes"][-1]["room_id"] == r2


def test_different_floor_route_through_stairs(nav_client):
    """Test 6: Different-floor route via verified staircase (Ground -> First Floor)."""
    client, db_file = nav_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "226")
    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    assert [f["short_label"] for f in data["floors_involved"]] == ["G", "F1"]
    assert len(data["floor_transitions"]) == 1
    tr = data["floor_transitions"][0]
    assert tr["from_floor_short"] == "G"
    assert tr["to_floor_short"] == "F1"
    assert tr["stair_code"].startswith("STAIR_CORE_")


def test_multiple_floor_transitions(nav_client):
    """Test 7: Multi-floor route across 5 floors (B1 -> G -> F1 -> F2 -> F3)."""
    client, db_file = nav_client
    r1 = _room_id(db_file, "M-002")
    r2 = _room_id(db_file, "404")
    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 200
    data = res.get_json()
    assert [f["short_label"] for f in data["floors_involved"]] == ["B1", "G", "F1", "F2", "F3"]
    assert len(data["floor_transitions"]) == 4


def test_blocked_edges_avoided(nav_client):
    """Test 8: Blocking the shortest corridor/staircase edge forces Dijkstra to reroute."""
    client, db_file = nav_client
    r1 = _room_id(db_file, "128")
    r2 = _room_id(db_file, "226")

    res_initial = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res_initial.status_code == 200
    initial_data = res_initial.get_json()
    stair_edge_id = initial_data["floor_transitions"][0]["edge_id"]
    initial_stair = initial_data["floor_transitions"][0]["stair_code"]

    login_res = client.post("/api/admin/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    assert login_res.status_code == 200
    csrf_headers = {"X-CSRF-Token": login_res.get_json()["csrf_token"]}

    patch_res = client.patch(
        f"/api/navigation/edges/{stair_edge_id}",
        json={"is_blocked": True},
        headers=csrf_headers,
    )
    assert patch_res.status_code == 200

    try:
        res_rerouted = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
        assert res_rerouted.status_code == 200
        rerouted_data = res_rerouted.get_json()
        assert rerouted_data["floor_transitions"][0]["edge_id"] != stair_edge_id
        assert rerouted_data["floor_transitions"][0]["stair_code"] != initial_stair
    finally:
        client.patch(
            f"/api/navigation/edges/{stair_edge_id}",
            json={"is_blocked": False},
            headers=csrf_headers,
        )
        client.post("/api/admin/logout")


def test_unreachable_destination_returns_clear_error(nav_client):
    """Test 9: Basement 2 has unconfirmed staircase connectivity, returning HTTP 422."""
    client, db_file = nav_client
    r1 = _room_id(db_file, "CSBS-L")
    r2 = _room_id(db_file, "128")
    res = client.post("/api/navigate/route", json={"from_room_id": r1, "to_room_id": r2})
    assert res.status_code == 422
    data = res.get_json()
    assert data["code"] == "NO_PATH"
    assert "No valid walkable route" in data["error"]


def test_no_route_passes_through_walls(nav_client):
    """Test 10: Routes respect WALL / BLOCK lines on 2nd and 3rd floors (never cross walls)."""
    from database._seed_navigation_graph import _segments_intersect
    client, db_file = nav_client

    sw_block = ((196.0, 697.4), (220.1, 625.9))
    r_civil = _room_id(db_file, "Civil-Lab")
    r_410 = _room_id(db_file, "410")
    res = client.post("/api/navigate/route", json={"from_room_id": r_civil, "to_room_id": r_410})
    assert res.status_code == 200
    data = res.get_json()
    node_map = {n["id"]: n for n in data["nodes"]}
    for edge in data["edges"]:
        n1 = node_map[edge["start_node_id"]]
        n2 = node_map[edge["end_node_id"]]
        if n1["floor_number"] == 3 and n2["floor_number"] == 3:
            assert not _segments_intersect(
                (n1["x_coord"], n1["y_coord"]), (n2["x_coord"], n2["y_coord"]),
                sw_block[0], sw_block[1]
            ), "Route crossed 3rd floor SW BLOCK wall!"

    east_wall = ((890.4, 407.2), (960.0, 407.2))
    r_325 = _room_id(db_file, "325")
    r_param = _room_id(db_file, "PARAM")
    res2 = client.post("/api/navigate/route", json={"from_room_id": r_325, "to_room_id": r_param})
    assert res2.status_code == 200
    data2 = res2.get_json()
    node_map2 = {n["id"]: n for n in data2["nodes"]}
    for edge in data2["edges"]:
        n1 = node_map2[edge["start_node_id"]]
        n2 = node_map2[edge["end_node_id"]]
        if n1["floor_number"] == 2 and n2["floor_number"] == 2:
            assert not _segments_intersect(
                (n1["x_coord"], n1["y_coord"]), (n2["x_coord"], n2["y_coord"]),
                east_wall[0], east_wall[1]
            ), "Route crossed 2nd floor East WALL!"


def test_existing_pages_and_graph_endpoint(nav_client):
    """Test 12: Existing pages (/, /navigate, /api/health, /api/floors/<id>/graph) work."""
    client, _ = nav_client
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert b"SMART COLLEGE INDOOR" in r_home.data
    assert b"NAVIGATION SYSTEM" in r_home.data
    assert b"Find My Way" in r_home.data
    assert b"Start Navigating" in r_home.data
    assert b"Project Information" in r_home.data
    assert b"Explore Project" in r_home.data
    assert b'href="/search"' in r_home.data
    assert b"NAVX" not in r_home.data
    assert b"Interactive 2D Campus Wayfinding" not in r_home.data

    r_nav = client.get("/navigate")
    assert r_nav.status_code == 200
    assert b"map-viewport" in r_nav.data
    assert b"DIRECTIONS" in r_nav.data

    r_health = client.get("/api/health")
    assert r_health.status_code == 200

    floors = client.get("/api/floors").get_json()["floors"]
    g_res = client.get(f"/api/floors/{floors[2]['id']}/graph")
    assert g_res.status_code == 200
    g_data = g_res.get_json()
    assert g_data["node_count"] > 0 and g_data["edge_count"] > 0


def test_dijkstra_optimality_against_independent_solver_and_graph_fixes(nav_client):
    """
    Independent shortest-path verification:
    1. Synthetic small graph where a 3-hop path (12m) beats a 1-hop path (20m) + stale PQ entries.
    2. Real campus graph: Dijkstra matches independent Bellman-Ford across diverse routes.
    3. Ground Floor East corridor directly connects STAIR_B1_G_EAST (G_E_MID) -> Room 110 without detour.
    4. Centre of Excellence (Mech) and Room 128 are separate rooms with separate doorways.
    5. Routes begin/end at actual room_door entrances and never zig-zag into offset stair entries.
    """
    from navigation.graph import NavEdge, NavNode, NavigationGraph, load_navigation_graph
    from navigation.dijkstra import find_shortest_path
    from navigation.calibration import edge_routing_weight

    sg = NavigationGraph()
    nodes = [
        NavNode(1, 1, 0, "G", "room_door", 0, 0, room_id=10, label="Door A"),
        NavNode(2, 1, 0, "G", "corridor_waypoint", 5, 0, label="W1"),
        NavNode(3, 1, 0, "G", "corridor_waypoint", 10, 0, label="W2"),
        NavNode(4, 1, 0, "G", "room_door", 20, 0, room_id=20, label="Door B"),
    ]
    for n in nodes:
        sg.nodes[n.id] = n
        sg.adjacency[n.id] = []
    sg.room_to_nodes = {10: [1], 20: [4]}
    edges = [
        NavEdge(1, 1, 4, 20.0, "corridor", False, True, True),
        NavEdge(2, 1, 2, 3.0,  "corridor", False, True, True),
        NavEdge(3, 2, 3, 4.0,  "corridor", False, True, True),
        NavEdge(4, 3, 4, 5.0,  "corridor", False, True, True),
    ]
    for e in edges:
        sg.edges[e.id] = e
        sg.adjacency[e.start_node_id].append((e.end_node_id, e))
        sg.adjacency[e.end_node_id].append((e.start_node_id, e))

    syn = find_shortest_path(sg, source_room_id=10, dest_room_id=20)
    assert [n["id"] for n in syn["nodes"]] == [1, 2, 3, 4]
    assert syn["total_distance"] == 12.0

    _, db_file = nav_client
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    graph = load_navigation_graph(conn)

    def bellman_ford_cost(src_ids, dst_set):
        dist = {nid: float("inf") for nid in graph.nodes}
        for s in src_ids:
            dist[s] = 0.0
        all_e = []
        for u_id, n in graph.nodes.items():
            if n.is_restricted:
                continue
            for v_id, e in graph.neighbors(u_id, False, False, False):
                all_e.append((u_id, v_id, edge_routing_weight(e)))
        for _ in range(len(graph.nodes) - 1):
            changed = False
            for u, v, w in all_e:
                if dist[u] + w < dist[v] - 1e-9:
                    dist[v] = dist[u] + w
                    changed = True
            if not changed:
                break
        return min(dist[d] for d in dst_set)

    pairs = [("COE-Mech", "128"), ("110", "111"), ("128", "114-SCADA"), ("128", "226"), ("128", "320"), ("Staff", "110")]
    for a, b in pairs:
        ra, rb = _room_id(db_file, a), _room_id(db_file, b)
        res = find_shortest_path(graph, source_room_id=ra, dest_room_id=rb)
        bf = bellman_ford_cost(graph.get_room_entry_nodes(ra), set(graph.get_room_entry_nodes(rb)))
        assert abs(res["routing_cost"] - bf) < 1e-4, f"Dijkstra != Bellman-Ford for {a}->{b}"
        assert res["nodes"][0]["node_type"] == "room_door"
        assert res["nodes"][-1]["node_type"] == "room_door"

    r_staff_110 = find_shortest_path(graph, source_room_id=_room_id(db_file, "Staff"), dest_room_id=_room_id(db_file, "110"))
    labels = [n["label"] for n in r_staff_110["nodes"]]
    assert "G_E_BOT" not in labels and "Corridor @ 111" not in labels, f"Unexpected East corridor detour: {labels}"

    r_127_128 = find_shortest_path(graph, source_room_id=_room_id(db_file, "127"), dest_room_id=_room_id(db_file, "128"))
    assert all(n["node_type"] != "stair_entry" for n in r_127_128["nodes"])
    conn.close()


def test_one_box_one_room_independent_search_and_routing(nav_client):
    """
    Verify ONE BOX = ONE ROOM = ONE ROOM NAME across all 6 floors:
    - Key separated rooms exist as independent SQLite records with distinct door anchors.
    - No room name merges two distinct adjacent rooms.
    - Each room is independently searchable via /api/search and routable via /api/navigate/route.
    """
    client, db_file = nav_client
    separated_pairs = [
        ("110", "Account Section", "111", "Admission/Scholorship Section"),
        ("COE-Mech", "Centre of Excellence (Mech)", "128", "Room 128"),
        ("Admin-Office", "Administrative Office", "132", "Room 132"),
        ("202", "202 Lab", "Research-Centre", "Research Centre"),
        ("319", "Room 319", "Jnana-Bhuktha", "Jnana Bhuktha"),
        ("413", "Room 413", "CIVIL-COE", "Civil COE"),
        ("410", "Room 410", "Civil-Lab", "Civil Lab"),
        ("Humanities", "Department of Humanities", "114", "Room 114"),
    ]
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    for num_a, name_a, num_b, name_b in separated_pairs:
        ra = conn.execute("SELECT id, room_name FROM rooms WHERE room_number = ?", (num_a,)).fetchone()
        rb = conn.execute("SELECT id, room_name FROM rooms WHERE room_number = ?", (num_b,)).fetchone()
        assert ra is not None and rb is not None, f"Missing separated room pair: {num_a}, {num_b}"
        assert ra["id"] != rb["id"]
        assert ra["room_name"] == name_a
        assert rb["room_name"] == name_b

        sa = client.get(f"/api/search?q={name_a}").get_json()["results"]
        sb = client.get(f"/api/search?q={name_b}").get_json()["results"]
        assert any(r["room_number"] == num_a for r in sa), f"{num_a} ({name_a}) not found in search"
        assert any(r["room_number"] == num_b for r in sb), f"{num_b} ({name_b}) not found in search"

        route_res = client.post("/api/navigate/route", json={"from_room_id": ra["id"], "to_room_id": rb["id"]})
        assert route_res.status_code == 200, f"Route failed {num_a} -> {num_b}: {route_res.get_json()}"
        body = route_res.get_json()
        assert body["total_distance"] > 0
        assert body["nodes"][0]["x_coord"] != body["nodes"][-1]["x_coord"] or body["nodes"][0]["y_coord"] != body["nodes"][-1]["y_coord"]

    for num in ("210", "HOD-1F", "HOD-3F"):
        rid = _room_id(db_file, num)
        r_test = client.post("/api/navigate/route", json={"from_room_id": _room_id(db_file, "128"), "to_room_id": rid})
        assert r_test.status_code == 200, f"Route to {num} failed"
    conn.close()


def test_three_page_journey_and_validation_cases(nav_client):
    """
    Verify the complete 3-page flow (Page 1 `/` -> Page 2 `/search` -> Page 3 `/navigate`)
    plus key routing cases: same-floor, G->F1, G->F2, B1->G, swap symmetry, invalid IDs,
    unreachable destination (B2->G), restricted Principal Office, and blocked corridor edge.
    """
    client, db_file = nav_client

    p1 = client.get("/")
    assert p1.status_code == 200
    assert b"SMART COLLEGE INDOOR" in p1.data
    assert b"NAVIGATION SYSTEM" in p1.data
    assert b"Find My Way" in p1.data
    assert b"Project Information" in p1.data
    assert b"without getting lost." in p1.data
    assert b'href="/search"' in p1.data
    assert b"NAVX" not in p1.data
    assert b"Admin Login" not in p1.data

    p2 = client.get("/search")
    assert p2.status_code == 200
    assert b"Back to Home" in p2.data
    assert b"Smart College Indoor Navigation" in p2.data
    assert b"Indoor Navigation" in p2.data
    assert b"Search for starting point..." in p2.data
    assert b"Search for destination..." in p2.data
    assert b"btn-page2-swap" in p2.data
    assert b"Start Navigation" in p2.data
    assert b"NAVX" not in p2.data

    p2_err = client.get("/search?error=Test+route+error")
    assert p2_err.status_code == 200
    assert b"Test route error" in p2_err.data

    r128 = _room_id(db_file, "128")
    r110 = _room_id(db_file, "110")
    r226 = _room_id(db_file, "226")
    r320 = _room_id(db_file, "320")
    r_staff = _room_id(db_file, "Staff")
    r_csbs = _room_id(db_file, "CSBS-L")
    r_princ = _room_id(db_file, "Principal")

    p3 = client.get(f"/navigate?from_room_id={r128}&to_room_id={r226}")
    assert p3.status_code == 200
    assert b"scin_active_route" in p3.data

    sf_ab = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r110, "max_routes": 1})
    sf_ba = client.post("/api/navigate/route", json={"from_room_id": r110, "to_room_id": r128, "max_routes": 1})
    assert sf_ab.status_code == 200 and sf_ba.status_code == 200
    assert abs(sf_ab.get_json()["total_distance"] - sf_ba.get_json()["total_distance"]) < 0.05
    assert sf_ab.get_json()["directions"][-1]["action"] == "arrive"

    g_f1 = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r226, "max_routes": 1})
    assert g_f1.status_code == 200
    assert len(g_f1.get_json()["floor_transitions"]) == 1

    g_f2 = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r320, "max_routes": 1})
    assert g_f2.status_code == 200
    assert len(g_f2.get_json()["floor_transitions"]) == 2

    b1_g = client.post("/api/navigate/route", json={"from_room_id": r_staff, "to_room_id": r110, "max_routes": 1})
    assert b1_g.status_code == 200
    assert len(b1_g.get_json()["floor_transitions"]) == 1

    inv = client.post("/api/navigate/route", json={"from_room_id": 999999, "to_room_id": r110})
    assert inv.status_code == 404

    unreach = client.post("/api/navigate/route", json={"from_room_id": r_csbs, "to_room_id": r128})
    assert unreach.status_code == 422

    restr = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r_princ})
    assert restr.status_code == 422

    conn = sqlite3.connect(str(db_file))
    mid_edge_id = sf_ab.get_json()["edges"][len(sf_ab.get_json()["edges"]) // 2]["id"]
    door_edge_id = sf_ab.get_json()["edges"][0]["id"]
    conn.execute("UPDATE navigation_edges SET is_blocked = 1 WHERE id = ?", (mid_edge_id,))
    conn.commit()
    try:
        detour = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r110, "max_routes": 1})
        assert detour.status_code == 200
        assert all(e["id"] != mid_edge_id for e in detour.get_json()["edges"])
    finally:
        conn.execute("UPDATE navigation_edges SET is_blocked = 0 WHERE id = ?", (mid_edge_id,))
        conn.commit()

    conn.execute("UPDATE navigation_edges SET is_blocked = 1 WHERE id = ?", (door_edge_id,))
    conn.commit()
    try:
        blocked_res = client.post("/api/navigate/route", json={"from_room_id": r128, "to_room_id": r110, "max_routes": 1})
        assert blocked_res.status_code == 422
    finally:
        conn.execute("UPDATE navigation_edges SET is_blocked = 0 WHERE id = ?", (door_edge_id,))
        conn.commit()
        conn.close()


def test_optimal_staircase_selection_all_30_interfloor_pairs(nav_client):
    """
    Exhaustively verify intelligent staircase selection across ALL 30 directed
    inter-floor combinations across all 6 floors:
    - Destination-oriented staircase switching (210->410 uses SW, 210->403 uses SE, 210->415 uses NW).
    - Every valid route matches an independent Bellman-Ford optimal solver and beats/ties every single-core alternative.
    - Bidirectional symmetry, blocked staircase rerouting, and unverified Basement 2 exclusion.
    """
    from navigation.calibration import edge_routing_weight
    from navigation.dijkstra import find_shortest_path
    from navigation.graph import load_navigation_graph

    client, db_file = nav_client

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    graph = load_navigation_graph(conn)

    floor_reps = {
        -2: ("CSBS-L", "Basement 2"),
        -1: ("Staff", "Basement 1"),
         0: ("118", "Ground Floor"),
         1: ("210", "First Floor"),
         2: ("309", "Second Floor"),
         3: ("410", "Third Floor"),
    }

    def bellman_ford_min(src_ids, dst_set):
        dist = {nid: float("inf") for nid in graph.nodes}
        for s in src_ids:
            dist[s] = 0.0
        edges_list = []
        for u_id, n in graph.nodes.items():
            if n.is_restricted:
                continue
            for v_id, e in graph.neighbors(u_id, False, False, False):
                edges_list.append((u_id, v_id, edge_routing_weight(e)))
        for _ in range(len(graph.nodes) - 1):
            changed = False
            for u, v, w in edges_list:
                if dist[u] + w < dist[v] - 1e-9:
                    dist[v] = dist[u] + w
                    changed = True
            if not changed:
                break
        return min(dist[d] for d in dst_set)

    valid_pairs_checked = 0
    unreachable_b2_checked = 0
    for f_src, (r_src, _) in floor_reps.items():
        for f_dst, (r_dst, _) in floor_reps.items():
            if f_src == f_dst:
                continue
            id_src = _room_id(db_file, r_src)
            id_dst = _room_id(db_file, r_dst)
            res = client.post("/api/navigate/route", json={"from_room_id": id_src, "to_room_id": id_dst, "max_routes": 1})
            if f_src == -2 or f_dst == -2:
                assert res.status_code == 422, f"Expected 422 for unverified B2 pair {r_src}->{r_dst}"
                unreachable_b2_checked += 1
            else:
                assert res.status_code == 200, f"Expected 200 for {r_src}->{r_dst}"
                data = res.get_json()
                bf_cost = bellman_ford_min(graph.get_room_entry_nodes(id_src), set(graph.get_room_entry_nodes(id_dst)))
                assert abs(data["routing_cost"] - bf_cost) < 1e-3, f"Suboptimal route for {r_src}->{r_dst}: {data['routing_cost']} vs BF {bf_cost}"
                assert len(data["floor_transitions"]) == abs(f_dst - f_src)
                assert all(tr["connection_verified"] is True for tr in data["floor_transitions"])
                valid_pairs_checked += 1

    assert valid_pairs_checked == 20
    assert unreachable_b2_checked == 10

    expected_stairs = [
        ("210", "410", "STAIR_CORE_SW"),
        ("210", "403", "STAIR_CORE_SE"),
        ("210", "415", "STAIR_CORE_NW"),
        ("229", "419", "STAIR_CORE_NE"),
    ]
    for src_num, dst_num, expected_core in expected_stairs:
        ra, rb = _room_id(db_file, src_num), _room_id(db_file, dst_num)
        opt = find_shortest_path(graph, source_room_id=ra, dest_room_id=rb)
        used_cores = [tr["stair_code"] for tr in opt["floor_transitions"]]
        assert used_cores == [expected_core, expected_core], f"{src_num}->{dst_num}: expected {expected_core}, got {used_cores}"

        rev = find_shortest_path(graph, source_room_id=rb, dest_room_id=ra)
        assert abs(opt["routing_cost"] - rev["routing_cost"]) < 1e-3
        assert [tr["stair_code"] for tr in rev["floor_transitions"]] == [expected_core, expected_core]

        for comp_core in ("STAIR_CORE_NW", "STAIR_CORE_NE", "STAIR_CORE_SW", "STAIR_CORE_SE"):
            excl = {
                eid for eid, e in graph.edges.items()
                if e.edge_type == "staircase" and graph.nodes[e.start_node_id].stair_code != comp_core
            }
            comp = find_shortest_path(graph, source_room_id=ra, dest_room_id=rb, excluded_edge_ids=excl)
            assert opt["routing_cost"] <= comp["routing_cost"] + 1e-6

    opt_210_410 = find_shortest_path(graph, source_room_id=_room_id(db_file, "210"), dest_room_id=_room_id(db_file, "410"))
    sw_f1_f2_eid = opt_210_410["floor_transitions"][0]["edge_id"]
    conn.execute("UPDATE navigation_edges SET is_blocked = 1 WHERE id = ?;", (sw_f1_f2_eid,))
    conn.commit()
    try:
        r_blk = client.post(
            "/api/navigate/route",
            json={"from_room_id": _room_id(db_file, "210"), "to_room_id": _room_id(db_file, "410"), "max_routes": 1},
        )
        assert r_blk.status_code == 200
        blk_data = r_blk.get_json()
        assert all(tr["edge_id"] != sw_f1_f2_eid for tr in blk_data["floor_transitions"])
        assert blk_data["floor_transitions"][0]["stair_code"] == "STAIR_CORE_SE"
    finally:
        conn.execute("UPDATE navigation_edges SET is_blocked = 0 WHERE id = ?;", (sw_f1_f2_eid,))
        conn.commit()
        conn.close()


def test_room_120_to_413_all_staircases_and_destination_dependent_selection(nav_client):
    """
    Verify Room 120 (Ground) -> Room 413 (Third Floor) compares every valid Ground Floor
    staircase (including hybrid shaft switches), selects the provably lowest total route cost
    (STAIR_CORE_NW), and switches staircase selection dynamically from the same origin (120)
    across all 5 verified shafts depending on destination.
    """
    client, db_file = nav_client

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    graph = load_navigation_graph(conn)

    r120 = _room_id(db_file, "120")
    r413 = _room_id(db_file, "413")

    api_res = client.post("/api/navigate/route", json={"from_room_id": r120, "to_room_id": r413, "max_routes": 1})
    assert api_res.status_code == 200
    best = api_res.get_json()
    assert [tr["stair_code"] for tr in best["floor_transitions"]] == ["STAIR_CORE_NW"] * 3

    all_stair_eids = {eid for eid, e in graph.edges.items() if e.edge_type == "staircase"}
    shaft_costs = {}
    for code in ("STAIR_CORE_NW", "STAIR_CORE_NE", "STAIR_CORE_SW", "STAIR_CORE_SE"):
        excl = {
            eid for eid in all_stair_eids
            if graph.nodes[graph.edges[eid].start_node_id].stair_code != code
        }
        comp = find_shortest_path(graph, source_room_id=r120, dest_room_id=r413, excluded_edge_ids=excl)
        shaft_costs[code] = comp["routing_cost"]
        assert best["routing_cost"] <= comp["routing_cost"] + 1e-6

    assert shaft_costs["STAIR_CORE_NW"] < shaft_costs["STAIR_CORE_NE"]
    assert shaft_costs["STAIR_CORE_NW"] < shaft_costs["STAIR_CORE_SE"]
    assert shaft_costs["STAIR_CORE_NW"] < shaft_costs["STAIR_CORE_SW"]

    rev = find_shortest_path(graph, source_room_id=r413, dest_room_id=r120)
    assert abs(rev["routing_cost"] - best["routing_cost"]) < 1e-3
    assert [tr["stair_code"] for tr in rev["floor_transitions"]] == ["STAIR_CORE_NW"] * 3

    same_origin_cases = [
        ("120", "413", "STAIR_CORE_NW"),
        ("120", "CIVIL-COE", "STAIR_CORE_NE"),
        ("120", "410", "STAIR_CORE_SW"),
        ("120", "403", "STAIR_CORE_SE"),
        ("120", "M-003", "STAIR_B1_G_EAST"),
    ]
    for src, dst, expected_code in same_origin_cases:
        ra, rb = _room_id(db_file, src), _room_id(db_file, dst)
        rt = find_shortest_path(graph, source_room_id=ra, dest_room_id=rb)
        assert rt["floor_transitions"][0]["stair_code"] == expected_code, (
            f"{src}->{dst}: expected {expected_code}, got {[t['stair_code'] for t in rt['floor_transitions']]}"
        )
        rt_rev = find_shortest_path(graph, source_room_id=rb, dest_room_id=ra)
        assert abs(rt["routing_cost"] - rt_rev["routing_cost"]) < 1e-3
        assert rt_rev["floor_transitions"][-1]["stair_code"] == expected_code

    staff_row = conn.execute(
        "SELECT x_coord, y_coord, is_verified FROM staircases WHERE stair_code = 'STAIR_G_SE_STAFF';"
    ).fetchone()
    assert staff_row is not None
    assert abs(staff_row["x_coord"] - 921.9) < 0.2 and abs(staff_row["y_coord"] - 713.6) < 0.2
    assert staff_row["is_verified"] == 0
    conn.close()
