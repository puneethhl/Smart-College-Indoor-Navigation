"""
routes/navigation_routes.py — Navigation Web View & Search Blueprint
=====================================================================
Renders the interactive floor navigation page and provides cross-campus
room and verified facility search, Dijkstra shortest path, and Yen's K-shortest
loopless alternative routes.

Endpoints:
- GET   /navigate                        : Interactive 2D floor map navigation page
- GET   /api/search                      : Unified room & verified facility search endpoint
- POST  /api/navigate/route              : Dijkstra + Yen's loopless route calculation
- GET   /api/navigate/route              : Query-param alias for route calculation
- POST  /api/navigate/alternatives       : Alias for multi-route calculation
- GET   /api/floors/<id>/graph           : Inspect navigation nodes & edges on a floor
- PATCH /api/navigation/edges/<id>       : Admin-authenticated edge update endpoint
"""

import logging
import math
from typing import Optional
from flask import Blueprint, render_template, request, jsonify

from database.db import execute_db, query_db
from navigation.alternatives import find_k_shortest_paths_with_meta
from navigation.dijkstra import RouteNotFoundError
from navigation.graph import load_navigation_graph
from services.auth import admin_required, get_json_object

logger = logging.getLogger(__name__)

navigation_bp = Blueprint("navigation_bp", __name__)


@navigation_bp.route("/search", methods=["GET"])
def search_page():
    """
    Page 2 — Room Search Page.
    Allows users to select Starting Point and Destination from live SQLite records,
    swap locations, validate the shortest route via Dijkstra, and launch Page 3.
    """
    error_message = request.args.get("error", default="", type=str).strip()
    return render_template("search.html", error_message=error_message)


@navigation_bp.route("/navigate", methods=["GET"])
def navigate_page():
    """
    Page 3 — Main interactive 2D navigation map page.
    Client-side initialization reads route/floor query parameters directly.
    """
    return render_template("navigation.html")


@navigation_bp.route("/api/search", methods=["GET"])
def search():
    """
    Search for rooms and verified facilities matching a query term.
    Query params:
        ?q=Term (room number, room name, department, or facility name/category)
        ?floor_id=Optional filter to limit search to a single floor
    """
    query = request.args.get("q", default="", type=str).strip()
    floor_id = request.args.get("floor_id", type=int)

    if not query:
        return jsonify({"query": "", "count": 0, "results": []}), 200

    search_pattern = f"%{query}%"

    room_sql = """
        SELECT r.id, r.room_number, r.room_name, r.department, r.category,
               r.svg_element_id, COALESCE(r.is_restricted, 0) AS is_restricted,
               f.id AS floor_id, f.floor_name, f.floor_number,
               b.id AS building_id, b.building_name
        FROM rooms r
        JOIN floors f ON r.floor_id = f.id
        JOIN buildings b ON f.building_id = b.id
        WHERE (
            LOWER(r.room_number) LIKE LOWER(?)
            OR LOWER(r.room_name) LIKE LOWER(?)
            OR LOWER(COALESCE(r.department, '')) LIKE LOWER(?)
            OR LOWER(r.category) LIKE LOWER(?)
        )
    """
    room_args = [search_pattern, search_pattern, search_pattern, search_pattern]
    if floor_id:
        room_sql += " AND r.floor_id = ?"
        room_args.append(floor_id)
    room_sql += """
        ORDER BY
            CASE
                WHEN LOWER(r.room_number) = LOWER(?) OR LOWER(r.room_name) = LOWER(?) THEN 0
                WHEN LOWER(r.room_number) LIKE LOWER(?) OR LOWER(r.room_name) LIKE LOWER(?) THEN 1
                ELSE 2
            END,
            r.room_number ASC
        LIMIT 25;
    """
    room_args.extend([query, query, search_pattern, search_pattern])

    room_rows = query_db(room_sql, room_args)

    fac_sql = """
        SELECT fac.id, fac.facility_name, fac.category, fac.svg_element_id,
               fac.x_coord, fac.y_coord, fac.description,
               f.id AS floor_id, f.floor_name, f.floor_number,
               b.id AS building_id, b.building_name
        FROM facilities fac
        JOIN floors f ON fac.floor_id = f.id
        JOIN buildings b ON f.building_id = b.id
        WHERE (
            LOWER(fac.facility_name) LIKE LOWER(?)
            OR LOWER(fac.category) LIKE LOWER(?)
            OR LOWER(COALESCE(fac.description, '')) LIKE LOWER(?)
        )
          AND fac.x_coord IS NOT NULL AND fac.y_coord IS NOT NULL
    """
    fac_args = [search_pattern, search_pattern, search_pattern]
    if floor_id:
        fac_sql += " AND fac.floor_id = ?"
        fac_args.append(floor_id)
    fac_sql += " ORDER BY fac.facility_name ASC LIMIT 15;"

    fac_rows = query_db(fac_sql, fac_args)

    results = []
    for r in room_rows:
        results.append({
            "type": "room",
            "id": r["id"],
            "title": f"{r['room_number']} — {r['room_name']}",
            "room_number": r["room_number"],
            "room_name": r["room_name"],
            "department": r["department"],
            "category": r["category"],
            "svg_element_id": r["svg_element_id"],
            "is_restricted": bool(r["is_restricted"]),
            "floor_id": r["floor_id"],
            "floor_name": r["floor_name"],
            "building_id": r["building_id"],
            "building_name": r["building_name"],
        })

    for f in fac_rows:
        results.append({
            "type": "facility",
            "id": f["id"],
            "title": f"{f['facility_name']} ({f['category']})",
            "facility_name": f["facility_name"],
            "category": f["category"],
            "svg_element_id": f["svg_element_id"],
            "is_restricted": False,
            "x_coord": f["x_coord"],
            "y_coord": f["y_coord"],
            "description": f["description"],
            "floor_id": f["floor_id"],
            "floor_name": f["floor_name"],
            "building_id": f["building_id"],
            "building_name": f["building_name"],
        })

    return jsonify({
        "query": query,
        "count": len(results),
        "results": results,
    }), 200


def _parse_optional_int(val) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        raise ValueError("Boolean is not a valid integer ID.")
    return int(val)


def _load_endpoint_metadata(room_id: Optional[int], facility_id: Optional[int]):
    if room_id is not None:
        row = query_db(
            """SELECT r.id, r.room_number, r.room_name, r.department, r.category,
                      r.svg_element_id, COALESCE(r.is_restricted, 0) AS is_restricted,
                      f.id AS floor_id, f.floor_number, f.floor_name
               FROM rooms r
               JOIN floors f ON r.floor_id = f.id
               WHERE r.id = ?;""",
            (room_id,),
            one=True,
        )
        if not row:
            return None
        d = dict(row)
        d["endpoint_type"] = "room"
        d["is_restricted"] = bool(d["is_restricted"])
        return d

    if facility_id is not None:
        row = query_db(
            """SELECT fac.id, fac.facility_name AS room_number, fac.facility_name AS room_name,
                      'Campus Facility' AS department, fac.category, fac.svg_element_id,
                      0 AS is_restricted, f.id AS floor_id, f.floor_number, f.floor_name
               FROM facilities fac
               JOIN floors f ON fac.floor_id = f.id
               WHERE fac.id = ?;""",
            (facility_id,),
            one=True,
        )
        if not row:
            return None
        d = dict(row)
        d["endpoint_type"] = "facility"
        d["is_restricted"] = False
        return d

    return None


@navigation_bp.route("/api/navigate/route", methods=["GET", "POST"])
@navigation_bp.route("/api/navigate/alternatives", methods=["GET", "POST"])
def calculate_route():
    """
    Calculate the shortest valid indoor path and all available loopless
    alternative routes up to the configured search limit using Dijkstra + Yen's algorithm.
    Supports room-to-room, room-to-facility, facility-to-room, and facility-to-facility!
    """
    if request.method == "POST":
        try:
            src_data = get_json_object()
        except TypeError as exc:
            return jsonify({"error": str(exc), "code": "INVALID_JSON_PAYLOAD"}), 400
    else:
        src_data = request.args

    raw_from_room = src_data.get("from_room_id")
    raw_to_room = src_data.get("to_room_id")
    raw_from_fac = src_data.get("from_facility_id")
    raw_to_fac = src_data.get("to_facility_id")
    raw_max = src_data.get("max_routes")
    raw_k = src_data.get("k")

    try:
        from_room_id = _parse_optional_int(raw_from_room)
        to_room_id = _parse_optional_int(raw_to_room)
        from_facility_id = _parse_optional_int(raw_from_fac)
        to_facility_id = _parse_optional_int(raw_to_fac)
    except (TypeError, ValueError):
        return jsonify({
            "error": "Location IDs must be valid integers.",
            "code": "INVALID_ROOM_IDS",
        }), 400

    if (from_room_id is None and from_facility_id is None) or (to_room_id is None and to_facility_id is None):
        return jsonify({
            "error": "Both starting and destination room/facility IDs must be provided.",
            "code": "INVALID_ROOM_IDS",
        }), 400

    if (from_room_id is not None and from_facility_id is not None) or (
        to_room_id is not None and to_facility_id is not None
    ):
        return jsonify({
            "error": "Specify either a room ID or a facility ID per endpoint, not both.",
            "code": "AMBIGUOUS_ENDPOINT",
        }), 400

    settings_rows = query_db(
        "SELECT setting_key, setting_value FROM navigation_settings WHERE setting_key IN ('k_shortest_paths_count', 'max_route_search_limit');"
    )
    settings_map = {r["setting_key"]: r["setting_value"] for r in settings_rows}

    default_k = 3
    try:
        default_k = max(1, int(settings_map.get("k_shortest_paths_count", 3)))
    except (TypeError, ValueError):
        default_k = 3

    configured_max_limit = 15
    try:
        configured_max_limit = max(1, int(settings_map.get("max_route_search_limit", 15)))
    except (TypeError, ValueError):
        configured_max_limit = 15

    hard_cap = max(50, configured_max_limit)

    if raw_max is not None:
        try:
            k_count = max(1, min(hard_cap, int(raw_max)))
        except (TypeError, ValueError):
            k_count = configured_max_limit
    elif raw_k is not None:
        try:
            k_count = max(1, min(hard_cap, int(raw_k)))
        except (TypeError, ValueError):
            k_count = default_k
    else:
        k_count = default_k

    from_meta = _load_endpoint_metadata(from_room_id, from_facility_id)
    if not from_meta:
        return jsonify({
            "error": "Starting location was not found in the database.",
            "code": "SOURCE_NOT_FOUND",
        }), 404

    to_meta = _load_endpoint_metadata(to_room_id, to_facility_id)
    if not to_meta:
        return jsonify({
            "error": "Destination location was not found in the database.",
            "code": "DEST_NOT_FOUND",
        }), 404

    try:
        graph = load_navigation_graph()
        meta = find_k_shortest_paths_with_meta(
            graph,
            source_room_id=from_room_id,
            dest_room_id=to_room_id,
            k=k_count,
            source_facility_id=from_facility_id,
            dest_facility_id=to_facility_id,
        )
    except RouteNotFoundError as exc:
        return jsonify({
            "error": exc.message,
            "user_message": exc.user_message,
            "code": exc.code,
            "from_room": from_meta,
            "to_room": to_meta,
        }), 422

    routes = meta["routes"]
    primary = routes[0]

    return jsonify({
        "status": "ok",
        "from_room": from_meta,
        "to_room": to_meta,
        "route_count": len(routes),
        "is_exhaustive": meta["is_exhaustive"],
        "has_more_routes": meta["has_more_routes"],
        "search_limit": meta["search_limit"],
        "configured_max_limit": configured_max_limit,
        "routes": routes,
        "nodes": primary["nodes"],
        "edges": primary["edges"],
        "total_distance": primary["total_distance"],
        "horizontal_distance_metres": primary.get("horizontal_distance_metres"),
        "routing_cost": primary.get("routing_cost"),
        "is_calibrated": primary["is_calibrated"],
        "horizontal_calibrated": primary.get("horizontal_calibrated"),
        "has_uncalibrated_segments": primary.get("has_uncalibrated_segments"),
        "unverified_stair_count": primary.get("unverified_stair_count", 0),
        "distance_unit": primary["distance_unit"],
        "distance_display": primary["distance_display"],
        "estimated_walking_time_seconds": primary["estimated_walking_time_seconds"],
        "estimated_walking_time_display": primary["estimated_walking_time_display"],
        "floor_transition_count": primary["floor_transition_count"],
        "staircase_transition_count": primary["staircase_transition_count"],
        "staircases_used": primary["staircases_used"],
        "corridor_summary": primary["corridor_summary"],
        "limitations": primary["limitations"],
        "all_edges_verified": primary["all_edges_verified"],
        "unverified_edge_count": primary["unverified_edge_count"],
        "floors_involved": primary["floors_involved"],
        "floor_sequence": primary["floor_sequence"],
        "floor_transitions": primary["floor_transitions"],
        "directions": primary["directions"],
    }), 200


@navigation_bp.route("/api/floors/<int:floor_id>/graph", methods=["GET"])
def get_floor_graph(floor_id: int):
    """
    Retrieve navigation nodes, staircases, and edges for a specific floor.
    """
    floor = query_db("SELECT id, floor_number, floor_name FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Floor not found", "floor_id": floor_id}), 404

    nodes = query_db(
        """SELECT id, floor_id, node_type, x_coord, y_coord, room_id, facility_id,
                  staircase_id, door_angle, label, COALESCE(is_restricted, 0) AS is_restricted
           FROM navigation_nodes WHERE floor_id = ? ORDER BY id ASC;""",
        (floor_id,),
    )
    edges = query_db(
        """SELECT e.id, e.start_node_id, e.end_node_id, e.distance_metres, e.edge_type,
                  e.is_blocked, e.is_verified, COALESCE(e.connection_verified, 1) AS connection_verified,
                  n1.floor_id AS from_floor_id, n2.floor_id AS to_floor_id
           FROM navigation_edges e
           JOIN navigation_nodes n1 ON e.start_node_id = n1.id
           JOIN navigation_nodes n2 ON e.end_node_id = n2.id
           WHERE n1.floor_id = ? OR n2.floor_id = ?
           ORDER BY e.id ASC;""",
        (floor_id, floor_id),
    )
    staircases = query_db(
        """SELECT id, stair_code, floor_id, entry_node_id, landing_node_id, x_coord, y_coord,
                  label, connects_to_floors, is_verified
           FROM staircases WHERE floor_id = ? ORDER BY id ASC;""",
        (floor_id,),
    )

    return jsonify({
        "floor": dict(floor),
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": [dict(n) for n in nodes],
        "edges": [dict(e) for e in edges],
        "staircases": [dict(s) for s in staircases],
    }), 200


@navigation_bp.route("/api/navigation/edges/<int:edge_id>", methods=["PATCH"])
@admin_required
def update_navigation_edge(edge_id: int):
    """
    Update verified distance, verification flag, connection verification, or blocked status
    for a graph edge. Protected by `@admin_required` so public users cannot modify paths.
    """
    edge = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    if not edge:
        return jsonify({"error": "Navigation edge not found", "edge_id": edge_id}), 404

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    updates = []
    args = []

    if "distance_metres" in payload:
        try:
            raw_d = payload["distance_metres"]
            if isinstance(raw_d, bool):
                raise ValueError("Invalid boolean")
            dist = float(raw_d)
            if not math.isfinite(dist) or dist <= 0:
                return jsonify({"error": "distance_metres must be a finite number greater than 0"}), 400
            updates.append("distance_metres = ?")
            args.append(dist)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid distance_metres value"}), 400

    if "is_verified" in payload:
        updates.append("is_verified = ?")
        args.append(1 if payload["is_verified"] else 0)

    if "connection_verified" in payload:
        updates.append("connection_verified = ?")
        args.append(1 if payload["connection_verified"] else 0)

    if "is_blocked" in payload:
        updates.append("is_blocked = ?")
        args.append(1 if payload["is_blocked"] else 0)

    if not updates:
        return jsonify({"error": "No valid fields provided to update"}), 400

    args.append(edge_id)
    execute_db(f"UPDATE navigation_edges SET {', '.join(updates)} WHERE id = ?;", args)
    updated = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    return jsonify({"status": "updated", "edge": dict(updated)}), 200
