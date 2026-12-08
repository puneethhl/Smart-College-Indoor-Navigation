"""
routes/floor_routes.py — Floor and Building API Blueprints
==========================================================
Provides RESTful JSON endpoints for querying campus buildings, floors, rooms,
facilities, and floor map vector assets.

Endpoints:
- GET /api/buildings                 : List all buildings
- GET /api/buildings/<id>            : Get single building details
- GET /api/buildings/<id>/floors     : List floors for a specific building
- GET /api/floors                    : List floors (optional ?building_id= filter)
- GET /api/floors/<id>               : Get single floor metadata
- GET /api/floors/<id>/rooms         : List room inventory for a floor
- GET /api/floors/<id>/facilities    : List amenities/facilities for a floor
- GET /api/floors/<id>/map           : Serve verified SVG map file
"""

import logging
from pathlib import Path
from flask import Blueprint, jsonify, request, current_app, send_file

from database.db import query_db
from config import BaseConfig

logger = logging.getLogger(__name__)

floor_bp = Blueprint("floor_bp", __name__)


@floor_bp.route("/api/buildings", methods=["GET"])
def get_buildings():
    """
    Retrieve all registered campus buildings.
    """
    rows = query_db(
        """SELECT id, building_code, building_name, description, created_at
           FROM buildings
           ORDER BY building_name ASC;"""
    )
    buildings = [
        {
            "id": r["id"],
            "building_code": r["building_code"],
            "building_name": r["building_name"],
            "description": r["description"],
            "created_at": str(r["created_at"]) if r["created_at"] else None,
        }
        for r in rows
    ]
    return jsonify({"count": len(buildings), "buildings": buildings}), 200


@floor_bp.route("/api/buildings/<int:building_id>", methods=["GET"])
def get_building(building_id: int):
    """
    Retrieve details of a single building by ID.
    """
    row = query_db(
        """SELECT id, building_code, building_name, description, created_at
           FROM buildings
           WHERE id = ?;""",
        (building_id,),
        one=True
    )
    if not row:
        return jsonify({"error": "Building not found", "building_id": building_id}), 404

    return jsonify({
        "id": row["id"],
        "building_code": row["building_code"],
        "building_name": row["building_name"],
        "description": row["description"],
        "created_at": str(row["created_at"]) if row["created_at"] else None,
    }), 200


@floor_bp.route("/api/buildings/<int:building_id>/floors", methods=["GET"])
def get_building_floors(building_id: int):
    """
    Retrieve all floors belonging to a specific building, ordered by floor_number.
    """
    b_row = query_db("SELECT id, building_name FROM buildings WHERE id = ?;", (building_id,), one=True)
    if not b_row:
        return jsonify({"error": "Building not found", "building_id": building_id}), 404

    rows = query_db(
        """SELECT id, building_id, floor_number, floor_name, map_path, created_at
           FROM floors
           WHERE building_id = ?
           ORDER BY floor_number ASC;""",
        (building_id,)
    )
    floors = [
        {
            "id": r["id"],
            "building_id": r["building_id"],
            "floor_number": r["floor_number"],
            "floor_name": r["floor_name"],
            "map_path": r["map_path"],
            "has_map": bool(r["map_path"]),
            "created_at": str(r["created_at"]) if r["created_at"] else None,
        }
        for r in rows
    ]
    return jsonify({
        "building_id": building_id,
        "building_name": b_row["building_name"],
        "count": len(floors),
        "floors": floors
    }), 200


@floor_bp.route("/api/floors", methods=["GET"])
def get_floors():
    """
    List floors, optionally filtered by building_id query parameter.
    Example: /api/floors?building_id=1
    """
    building_id = request.args.get("building_id", type=int)

    if building_id is not None:
        return get_building_floors(building_id)

    rows = query_db(
        """SELECT f.id, f.building_id, b.building_name, f.floor_number, f.floor_name, f.map_path, f.created_at
           FROM floors f
           JOIN buildings b ON f.building_id = b.id
           ORDER BY b.building_name ASC, f.floor_number ASC;"""
    )
    floors = [
        {
            "id": r["id"],
            "building_id": r["building_id"],
            "building_name": r["building_name"],
            "floor_number": r["floor_number"],
            "floor_name": r["floor_name"],
            "map_path": r["map_path"],
            "has_map": bool(r["map_path"]),
            "created_at": str(r["created_at"]) if r["created_at"] else None,
        }
        for r in rows
    ]
    return jsonify({"count": len(floors), "floors": floors}), 200


@floor_bp.route("/api/floors/<int:floor_id>", methods=["GET"])
def get_floor(floor_id: int):
    """
    Retrieve single floor metadata by ID.
    """
    row = query_db(
        """SELECT f.id, f.building_id, b.building_name, b.building_code,
                  f.floor_number, f.floor_name, f.map_path, f.created_at
           FROM floors f
           JOIN buildings b ON f.building_id = b.id
           WHERE f.id = ?;""",
        (floor_id,),
        one=True
    )
    if not row:
        return jsonify({"error": "Floor not found", "floor_id": floor_id}), 404

    room_count = query_db(
        "SELECT COUNT(*) AS c FROM rooms WHERE floor_id = ?;", (floor_id,), one=True
    )["c"]
    facility_count = query_db(
        "SELECT COUNT(*) AS c FROM facilities WHERE floor_id = ?;", (floor_id,), one=True
    )["c"]

    return jsonify({
        "id": row["id"],
        "building_id": row["building_id"],
        "building_name": row["building_name"],
        "building_code": row["building_code"],
        "floor_number": row["floor_number"],
        "floor_name": row["floor_name"],
        "map_path": row["map_path"],
        "has_map": bool(row["map_path"]),
        "room_count": room_count,
        "facility_count": facility_count,
        "created_at": str(row["created_at"]) if row["created_at"] else None,
    }), 200


@floor_bp.route("/api/floors/<int:floor_id>/rooms", methods=["GET"])
def get_floor_rooms(floor_id: int):
    """
    Retrieve all rooms located on a given floor.
    """
    floor = query_db("SELECT id, floor_name FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Floor not found", "floor_id": floor_id}), 404

    room_cols = {c["name"] for c in query_db("PRAGMA table_info(rooms);")}
    restr_expr = "is_restricted" if "is_restricted" in room_cols else "0 AS is_restricted"
    rows = query_db(
        f"""SELECT id, floor_id, room_number, room_name, department, category, svg_element_id, {restr_expr}, description
            FROM rooms
            WHERE floor_id = ?
            ORDER BY room_number ASC;""",
        (floor_id,)
    )

    door_rows = query_db(
        """SELECT id AS node_id, room_id, node_type, x_coord, y_coord, door_angle, label
           FROM navigation_nodes
           WHERE floor_id = ? AND room_id IS NOT NULL AND node_type IN ('room', 'room_door')
           ORDER BY CASE node_type WHEN 'room_door' THEN 0 ELSE 1 END, id ASC;""",
        (floor_id,)
    )
    doors_by_room = {}
    for d in door_rows:
        rid = d["room_id"]
        if rid not in doors_by_room:
            doors_by_room[rid] = []
        if d["node_type"] == "room_door" or not any(
            existing["type"] == "room_door" for existing in doors_by_room[rid]
        ):
            doors_by_room[rid].append({
                "node_id": d["node_id"],
                "type": d["node_type"],
                "x": d["x_coord"],
                "y": d["y_coord"],
                "angle": d["door_angle"] if d["door_angle"] is not None else 0.0,
                "label": d["label"],
            })

    rooms = []
    for r in rows:
        r_doors = [d for d in doors_by_room.get(r["id"], []) if d["type"] == "room_door"] or doors_by_room.get(r["id"], [])
        primary = r_doors[0] if r_doors else None
        rooms.append({
            "id": r["id"],
            "floor_id": r["floor_id"],
            "floor_name": floor["floor_name"],
            "room_number": r["room_number"],
            "room_name": r["room_name"],
            "department": r["department"],
            "category": r["category"],
            "svg_element_id": r["svg_element_id"],
            "is_restricted": bool(r["is_restricted"]),
            "description": r["description"],
            "x_coord": primary["x"] if primary else None,
            "y_coord": primary["y"] if primary else None,
            "doors": r_doors,
        })
    return jsonify({
        "floor_id": floor_id,
        "floor_name": floor["floor_name"],
        "count": len(rooms),
        "rooms": rooms
    }), 200


@floor_bp.route("/api/floors/<int:floor_id>/facilities", methods=["GET"])
def get_floor_facilities(floor_id: int):
    """
    Retrieve all amenities/facilities located on a given floor.
    """
    floor = query_db("SELECT id, floor_name FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Floor not found", "floor_id": floor_id}), 404

    rows = query_db(
        """SELECT id, floor_id, facility_name, category, svg_element_id, x_coord, y_coord, description
           FROM facilities
           WHERE floor_id = ?
           ORDER BY facility_name ASC;""",
        (floor_id,)
    )
    facilities = [
        {
            "id": r["id"],
            "floor_id": r["floor_id"],
            "facility_name": r["facility_name"],
            "category": r["category"],
            "svg_element_id": r["svg_element_id"],
            "x_coord": r["x_coord"],
            "y_coord": r["y_coord"],
            "description": r["description"],
        }
        for r in rows
    ]
    return jsonify({
        "floor_id": floor_id,
        "floor_name": floor["floor_name"],
        "count": len(facilities),
        "facilities": facilities
    }), 200


@floor_bp.route("/api/floors/<int:floor_id>/map", methods=["GET"])
def get_floor_map(floor_id: int):
    """
    Serve the raw SVG vector floor plan for a specific floor.
    """
    floor = query_db("SELECT id, map_path, floor_name FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Floor not found", "floor_id": floor_id}), 404

    map_path = floor["map_path"]
    if not map_path:
        return jsonify({
            "error": "No floor plan assigned",
            "message": f"Floor '{floor['floor_name']}' does not have a map assigned yet.",
            "floor_id": floor_id
        }), 404

    static_folder = Path(current_app.config.get("STATIC_FOLDER", BaseConfig.STATIC_FOLDER))
    full_path = (static_folder / map_path).resolve()

    if not str(full_path).startswith(str(static_folder.resolve())):
        logger.warning("Directory traversal attempt detected: %s", map_path)
        return jsonify({"error": "Invalid map path"}), 403

    if not full_path.exists() or not full_path.is_file():
        return jsonify({
            "error": "Floor map file missing on disk",
            "path": map_path,
            "floor_id": floor_id
        }), 404

    return send_file(str(full_path), mimetype="image/svg+xml")
