"""
routes/admin_routes.py — Secure Campus Administration Dashboard & APIs
======================================================================
Provides session-authenticated + CSRF-protected administration endpoints for:
1. Secure login and logout (`/admin/login`, `/admin/logout`, `/api/admin/login`, `/api/admin/logout`)
2. Room CRUD & restricted-area management (`/api/admin/rooms`)
3. Floor metadata management (`/api/admin/floors`)
4. Navigation nodes & edges management (`/api/admin/nodes`, `/api/admin/edges`)
5. Staircases & inter-floor staircase link management (`/api/admin/staircases`, `/api/admin/staircase-links`)
6. Path blocking & unblocking (`/api/admin/edges/<id>/block`)
7. Room/facility categories & verified facilities CRUD (`/api/admin/categories`, `/api/admin/facilities`)
8. Map coordinate scale & navigation settings (`/api/admin/settings`)
9. Navigation graph connection validator & SVG integrity audit (`/api/admin/validate-graph`)
10. Project statistics overview (`/api/admin/stats`)

Public users cannot access any `/admin` view or `/api/admin/*` endpoint without
valid administrator session credentials.
"""

from collections import deque
import hashlib
import json
import logging
import math
import time
from typing import Any, Dict, List, Optional, Set

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from config import BaseConfig
from database.db import DatabaseIntegrityError, execute_db, get_db, query_db, transaction
from database.init_db import ensure_default_admin
from navigation.graph import load_navigation_graph
from services.auth import (
    admin_required,
    get_json_object,
    get_or_create_csrf_token,
    is_admin_authenticated,
    validate_csrf,
)

logger = logging.getLogger(__name__)

admin_bp = Blueprint("admin_bp", __name__)

ALLOWED_ROOM_CATEGORIES = [
    "Classroom",
    "Laboratory",
    "Faculty Office",
    "Administrative Office",
    "Seminar Hall",
    "Auditorium",
    "Library",
    "Conference Room",
    "Utility",
    "Other",
]

ALLOWED_FACILITY_CATEGORIES = [
    "Restroom (Men)",
    "Restroom (Women)",
    "Restroom (Gender-Neutral / Accessible)",
    "Water Dispenser",
    "Elevator",
    "Staircase",
    "Emergency Exit",
    "Fire Extinguisher",
    "First Aid / Medical",
    "Cafeteria / Canteen",
    "Help Desk / Reception",
    "Other",
]

ALLOWED_NODE_TYPES = [
    "room",
    "room_door",
    "corridor_waypoint",
    "corridor_intersection",
    "facility_entrance",
    "stair_entry",
    "stair_landing",
    "elevator_door",
    "building_entrance",
    "emergency_exit",
]

ALLOWED_EDGE_TYPES = [
    "corridor",
    "staircase",
    "elevator",
    "ramp",
    "outdoor_path",
]

EXPECTED_SVG_HASHES = {
    "basement2 (Underground 2).svg": "be7681b7da7c2ec468f5d009c6639af4d5f3469ec49ea5bafd877bf0b0016ece",
    "basement1 (Underground 1).svg": "8094417966b747ab76ae56fb72d464fcc83bdea24ab81b73dd49c7ccbf51b596",
    "ground_floor.svg":              "5124bbc5f0863c188e6e972318f78ec36da25260752f1cf261d6c66edc702787",
    "first_floor.svg":               "c99bdc847707eabf21ed2cec79341c02b4656a008069684922fa0dc4304a395a",
    "second_floor.svg":              "ebc26332c9eef02200922f828170550a62e3aae4fa01f446274bc8865961c0ae",
    "third_floor_plan.svg":          "485489210c3d75a3cdbc62ee217bda610742f4fe08096eec7dbc391de9e6c18b",
}

_FAILED_ATTEMPTS: Dict[str, List[float]] = {}
MAX_FAILED_ATTEMPTS = 8
LOCKOUT_WINDOW_SECONDS = 60.0


def _parse_int_field(val: Any, name: str, min_val: Optional[int] = None, max_val: Optional[int] = None) -> int:
    if val is None or val == "" or isinstance(val, bool):
        raise ValueError(f"Field '{name}' must be a valid integer.")
    try:
        iv = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{name}' must be a valid integer.") from exc
    if min_val is not None and iv < min_val:
        raise ValueError(f"Field '{name}' must be >= {min_val}.")
    if max_val is not None and iv > max_val:
        raise ValueError(f"Field '{name}' must be <= {max_val}.")
    return iv


def _parse_float_field(val: Any, name: str, min_val: Optional[float] = None, max_val: Optional[float] = None) -> float:
    if val is None or val == "" or isinstance(val, bool):
        raise ValueError(f"Field '{name}' must be a valid finite number.")
    try:
        fv = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{name}' must be a valid finite number.") from exc
    if not math.isfinite(fv):
        raise ValueError(f"Field '{name}' must be a finite number (NaN/Infinity not allowed).")
    if min_val is not None and fv < min_val:
        raise ValueError(f"Field '{name}' must be >= {min_val}.")
    if max_val is not None and fv > max_val:
        raise ValueError(f"Field '{name}' must be <= {max_val}.")
    return fv


def _is_rate_limited(ip_addr: str) -> bool:
    now = time.time()
    recent = [t for t in _FAILED_ATTEMPTS.get(ip_addr, []) if now - t < LOCKOUT_WINDOW_SECONDS]
    _FAILED_ATTEMPTS[ip_addr] = recent
    return len(recent) >= MAX_FAILED_ATTEMPTS


def _record_failed_attempt(ip_addr: str) -> None:
    _FAILED_ATTEMPTS.setdefault(ip_addr, []).append(time.time())


def _clear_failed_attempts(ip_addr: str) -> None:
    _FAILED_ATTEMPTS.pop(ip_addr, None)


def _ensure_admin_seeded() -> None:
    """Bootstrap admin from environment in non-production environments only when table is empty."""
    if current_app.config.get("ENV") == "production":
        return
    conn = get_db()
    ensure_default_admin(conn)
    conn.commit()


@admin_bp.route("/admin/login", methods=["GET", "POST"])
def login_page():
    """Render administrator login page or authenticate form submission."""
    _ensure_admin_seeded()
    if request.method == "GET":
        if is_admin_authenticated():
            return redirect(url_for("admin_bp.dashboard_page"))
        csrf_token = get_or_create_csrf_token()
        return render_template("login.html", csrf_token=csrf_token)

    ip_addr = request.remote_addr or "local"
    if _is_rate_limited(ip_addr):
        flash("Too many failed login attempts. Please wait a minute and try again.", "error")
        return render_template("login.html", csrf_token=get_or_create_csrf_token()), 429

    if current_app.config.get("WTF_CSRF_ENABLED", True) and not validate_csrf():
        flash("Session security token expired. Please submit the login form again.", "error")
        return render_template("login.html", csrf_token=get_or_create_csrf_token()), 403

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""

    admin_row = query_db(
        "SELECT id, username, password_hash, role, is_active FROM administrators WHERE username = ?;",
        (username,),
        one=True,
    )
    if not admin_row or not admin_row["is_active"] or not check_password_hash(admin_row["password_hash"], password):
        _record_failed_attempt(ip_addr)
        flash("Invalid administrator username or password.", "error")
        return render_template("login.html", csrf_token=get_or_create_csrf_token()), 401

    _clear_failed_attempts(ip_addr)
    session.clear()
    session.permanent = True
    session["admin_id"] = admin_row["id"]
    session["admin_username"] = admin_row["username"]
    session["admin_role"] = admin_row["role"]
    get_or_create_csrf_token()
    execute_db("UPDATE administrators SET last_login = CURRENT_TIMESTAMP WHERE id = ?;", (admin_row["id"],))

    next_url = request.args.get("next") or ""
    if next_url.startswith("/admin") and not next_url.startswith("//"):
        return redirect(next_url)
    return redirect(url_for("admin_bp.dashboard_page"))


@admin_bp.route("/api/admin/login", methods=["POST"])
def api_login():
    """JSON login endpoint for administrative API clients and automated tests."""
    _ensure_admin_seeded()
    ip_addr = request.remote_addr or "local"
    if _is_rate_limited(ip_addr):
        return jsonify({"error": "Too many failed login attempts.", "code": "RATE_LIMITED"}), 429

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")

    admin_row = query_db(
        "SELECT id, username, password_hash, role, is_active FROM administrators WHERE username = ?;",
        (username,),
        one=True,
    )
    if not admin_row or not admin_row["is_active"] or not check_password_hash(admin_row["password_hash"], password):
        _record_failed_attempt(ip_addr)
        return jsonify({"error": "Invalid administrator credentials.", "code": "INVALID_CREDENTIALS"}), 401

    _clear_failed_attempts(ip_addr)
    session.clear()
    session.permanent = True
    session["admin_id"] = admin_row["id"]
    session["admin_username"] = admin_row["username"]
    session["admin_role"] = admin_row["role"]
    csrf_token = get_or_create_csrf_token()
    execute_db("UPDATE administrators SET last_login = CURRENT_TIMESTAMP WHERE id = ?;", (admin_row["id"],))

    return jsonify({
        "status": "authenticated",
        "admin": {
            "id": admin_row["id"],
            "username": admin_row["username"],
            "role": admin_row["role"],
        },
        "csrf_token": csrf_token,
    }), 200


@admin_bp.route("/admin/logout", methods=["POST"])
def logout():
    """Clear administrator session via CSRF-protected POST and redirect to login page."""
    if current_app.config.get("WTF_CSRF_ENABLED", True) and is_admin_authenticated() and not validate_csrf():
        return jsonify({"error": "Invalid CSRF token."}), 403
    session.clear()
    flash("You have been signed out securely.", "info")
    return redirect(url_for("admin_bp.login_page"))


@admin_bp.route("/api/admin/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"status": "logged_out"}), 200


@admin_bp.route("/api/admin/me", methods=["GET"])
@admin_required
def api_me():
    return jsonify({
        "authenticated": True,
        "admin": {
            "id": session.get("admin_id"),
            "username": session.get("admin_username"),
            "role": session.get("admin_role"),
        },
        "csrf_token": get_or_create_csrf_token(),
    }), 200


@admin_bp.route("/admin", methods=["GET"])
@admin_bp.route("/admin/dashboard", methods=["GET"])
@admin_required
def dashboard_page():
    """Render the secure Campus Administration Dashboard."""
    csrf_token = get_or_create_csrf_token()
    return render_template(
        "admin.html",
        csrf_token=csrf_token,
        admin_username=session.get("admin_username"),
        admin_role=session.get("admin_role"),
        room_categories=ALLOWED_ROOM_CATEGORIES,
        facility_categories=ALLOWED_FACILITY_CATEGORIES,
        node_types=ALLOWED_NODE_TYPES,
        edge_types=ALLOWED_EDGE_TYPES,
    )


@admin_bp.route("/api/admin/stats", methods=["GET"])
@admin_required
def get_project_stats():
    """Return comprehensive real-time campus & navigation statistics."""
    buildings_cnt = query_db("SELECT COUNT(*) AS c FROM buildings;", one=True)["c"]
    floors_cnt = query_db("SELECT COUNT(*) AS c FROM floors;", one=True)["c"]
    rooms_cnt = query_db("SELECT COUNT(*) AS c FROM rooms;", one=True)["c"]
    restricted_rooms_cnt = query_db("SELECT COUNT(*) AS c FROM rooms WHERE COALESCE(is_restricted, 0) = 1;", one=True)["c"]
    facilities_cnt = query_db("SELECT COUNT(*) AS c FROM facilities;", one=True)["c"]
    nodes_cnt = query_db("SELECT COUNT(*) AS c FROM navigation_nodes;", one=True)["c"]
    edges_cnt = query_db("SELECT COUNT(*) AS c FROM navigation_edges;", one=True)["c"]
    blocked_edges_cnt = query_db("SELECT COUNT(*) AS c FROM navigation_edges WHERE is_blocked = 1;", one=True)["c"]
    verified_edges_cnt = query_db("SELECT COUNT(*) AS c FROM navigation_edges WHERE is_verified = 1;", one=True)["c"]
    unverified_conn_cnt = query_db(
        "SELECT COUNT(*) AS c FROM navigation_edges WHERE COALESCE(connection_verified, 1) = 0;",
        one=True,
    )["c"]
    staircases_cnt = query_db("SELECT COUNT(*) AS c FROM staircases;", one=True)["c"]
    verified_stairs_cnt = query_db("SELECT COUNT(*) AS c FROM staircases WHERE is_verified = 1;", one=True)["c"]

    rooms_by_floor = [
        dict(r)
        for r in query_db(
            """SELECT f.id AS floor_id, f.floor_number, f.floor_name, COUNT(r.id) AS room_count
               FROM floors f
               LEFT JOIN rooms r ON r.floor_id = f.id
               GROUP BY f.id
               ORDER BY f.floor_number ASC;"""
        )
    ]
    rooms_by_category = [
        dict(r)
        for r in query_db(
            "SELECT category, COUNT(*) AS count FROM rooms GROUP BY category ORDER BY count DESC;"
        )
    ]
    facilities_by_category = [
        dict(r)
        for r in query_db(
            "SELECT category, COUNT(*) AS count FROM facilities GROUP BY category ORDER BY count DESC;"
        )
    ]
    scale_row = query_db(
        "SELECT setting_value FROM navigation_settings WHERE setting_key = 'map_coordinate_scale';",
        one=True,
    )
    coord_scale = float(scale_row["setting_value"]) if scale_row else 1.0

    return jsonify({
        "buildings": buildings_cnt,
        "floors": floors_cnt,
        "rooms": rooms_cnt,
        "public_rooms": rooms_cnt - restricted_rooms_cnt,
        "restricted_rooms": restricted_rooms_cnt,
        "facilities": facilities_cnt,
        "navigation_nodes": nodes_cnt,
        "navigation_edges": edges_cnt,
        "blocked_edges": blocked_edges_cnt,
        "verified_distance_edges": verified_edges_cnt,
        "unverified_stair_connections": unverified_conn_cnt,
        "staircases": staircases_cnt,
        "verified_staircases": verified_stairs_cnt,
        "map_coordinate_scale": coord_scale,
        "is_scale_calibrated": verified_edges_cnt == edges_cnt and edges_cnt > 0 and coord_scale != 1.0,
        "rooms_by_floor": rooms_by_floor,
        "rooms_by_category": rooms_by_category,
        "facilities_by_category": facilities_by_category,
    }), 200


@admin_bp.route("/api/admin/rooms", methods=["GET", "POST"])
@admin_required
def admin_rooms():
    if request.method == "GET":
        floor_id = request.args.get("floor_id", type=int)
        q = (request.args.get("q") or "").strip()
        sql = """
            SELECT r.id, r.floor_id, f.floor_number, f.floor_name,
                   r.room_number, r.room_name, r.department, r.category,
                   r.svg_element_id, COALESCE(r.is_restricted, 0) AS is_restricted,
                   r.description
            FROM rooms r
            JOIN floors f ON r.floor_id = f.id
            WHERE 1=1
        """
        args = []
        if floor_id is not None:
            sql += " AND r.floor_id = ?"
            args.append(floor_id)
        if q:
            pat = f"%{q}%"
            sql += (
                " AND (LOWER(r.room_number) LIKE LOWER(?)"
                " OR LOWER(r.room_name) LIKE LOWER(?)"
                " OR LOWER(COALESCE(r.department, '')) LIKE LOWER(?))"
            )
            args.extend([pat, pat, pat])
        sql += " ORDER BY f.floor_number ASC, r.room_number ASC;"
        rows = [dict(r) for r in query_db(sql, args)]
        for r in rows:
            r["is_restricted"] = bool(r["is_restricted"])
        return jsonify({"count": len(rows), "rooms": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id"), "floor_id", min_val=1)
        dx = payload.get("x_coord")
        dy = payload.get("y_coord")
        has_coords = dx is not None and dy is not None and str(dx) != "" and str(dy) != ""
        dx_f = _parse_float_field(dx, "x_coord", min_val=0.0, max_val=10000.0) if has_coords else None
        dy_f = _parse_float_field(dy, "y_coord", min_val=0.0, max_val=10000.0) if has_coords else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    room_number = str(payload.get("room_number") or "").strip()
    room_name = str(payload.get("room_name") or "").strip()
    department = str(payload.get("department") or "General").strip()
    category = str(payload.get("category") or "Classroom").strip()
    svg_element_id = str(payload.get("svg_element_id") or "").strip() or None
    is_restricted = 1 if payload.get("is_restricted") else 0
    description = str(payload.get("description") or "").strip() or None

    if not room_number or not room_name:
        return jsonify({"error": "room_number and room_name are required."}), 400
    if category not in ALLOWED_ROOM_CATEGORIES:
        return jsonify({"error": f"Invalid room category '{category}'."}), 400

    floor = query_db("SELECT id FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Selected floor does not exist."}), 404

    dup = query_db(
        "SELECT id FROM rooms WHERE floor_id = ? AND room_number = ?;",
        (floor_id, room_number),
        one=True,
    )
    if dup:
        return jsonify({"error": f"Room '{room_number}' already exists on this floor."}), 409

    try:
        with transaction() as conn:
            room_id, _ = execute_db(
                """INSERT INTO rooms
                   (floor_id, room_number, room_name, department, category, svg_element_id, is_restricted, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?);""",
                (floor_id, room_number, room_name, department, category, svg_element_id, is_restricted, description),
                commit=False,
                db=conn,
            )

            if dx_f is not None and dy_f is not None:
                r_nid, _ = execute_db(
                    """INSERT INTO navigation_nodes
                       (floor_id, node_type, x_coord, y_coord, room_id, is_restricted, label)
                       VALUES (?, 'room', ?, ?, ?, ?, ?);""",
                    (floor_id, dx_f, dy_f, room_id, is_restricted, f"{room_number} ({room_name})"),
                    commit=False,
                    db=conn,
                )
                d_nid, _ = execute_db(
                    """INSERT INTO navigation_nodes
                       (floor_id, node_type, x_coord, y_coord, room_id, is_restricted, label)
                       VALUES (?, 'room_door', ?, ?, ?, ?, ?);""",
                    (floor_id, dx_f, dy_f, room_id, is_restricted, f"Door {room_number}"),
                    commit=False,
                    db=conn,
                )
                execute_db(
                    """INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres, edge_type, is_verified, connection_verified)
                       VALUES (?, ?, 1.0, 'corridor', 0, 1);""",
                    (r_nid, d_nid),
                    commit=False,
                    db=conn,
                )
                corr_nodes = query_db(
                    """SELECT id, x_coord, y_coord FROM navigation_nodes
                       WHERE floor_id = ? AND node_type IN ('corridor_waypoint', 'corridor_intersection')
                         AND COALESCE(is_restricted, 0) = 0;""",
                    (floor_id,),
                    db=conn,
                )
                if corr_nodes:
                    nearest = min(corr_nodes, key=lambda c: math.hypot(c["x_coord"] - dx_f, c["y_coord"] - dy_f))
                    dist = round(max(1.0, math.hypot(nearest["x_coord"] - dx_f, nearest["y_coord"] - dy_f)), 2)
                    execute_db(
                        """INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres, edge_type, is_verified, connection_verified)
                           VALUES (?, ?, ?, 'corridor', 0, 1);""",
                        (d_nid, nearest["id"], dist),
                        commit=False,
                        db=conn,
                    )
    except DatabaseIntegrityError as exc:
        return jsonify({"error": f"Database constraint conflict while creating room: {exc}"}), 409

    created = query_db("SELECT * FROM rooms WHERE id = ?;", (room_id,), one=True)
    return jsonify({"status": "created", "room": dict(created)}), 201


@admin_bp.route("/api/admin/rooms/<int:room_id>", methods=["PUT", "PATCH", "DELETE"])
@admin_required
def admin_room_detail(room_id: int):
    existing = query_db("SELECT * FROM rooms WHERE id = ?;", (room_id,), one=True)
    if not existing:
        return jsonify({"error": "Room not found.", "room_id": room_id}), 404

    if request.method == "DELETE":
        with transaction() as conn:
            execute_db(
                "DELETE FROM navigation_nodes WHERE room_id = ? AND node_type IN ('room', 'room_door');",
                (room_id,),
                commit=False,
                db=conn,
            )
            execute_db("DELETE FROM rooms WHERE id = ?;", (room_id,), commit=False, db=conn)
        return jsonify({"status": "deleted", "room_id": room_id}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id", existing["floor_id"]), "floor_id", min_val=1)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    room_number = str(payload.get("room_number", existing["room_number"])).strip()
    room_name = str(payload.get("room_name", existing["room_name"])).strip()
    if not room_number or not room_name:
        return jsonify({"error": "room_number and room_name cannot be empty."}), 400
    department = str(payload.get("department", existing["department"] or "")).strip()
    category = str(payload.get("category", existing["category"])).strip()
    svg_element_id = (
        str(payload["svg_element_id"]).strip() or None
        if "svg_element_id" in payload
        else existing["svg_element_id"]
    )
    is_restricted = (
        (1 if payload["is_restricted"] else 0)
        if "is_restricted" in payload
        else int(existing["is_restricted"] or 0)
    )
    description = (
        str(payload["description"]).strip() or None
        if "description" in payload
        else existing["description"]
    )

    if category not in ALLOWED_ROOM_CATEGORIES:
        return jsonify({"error": f"Invalid room category '{category}'."}), 400

    dup = query_db(
        "SELECT id FROM rooms WHERE floor_id = ? AND room_number = ? AND id != ?;",
        (floor_id, room_number, room_id),
        one=True,
    )
    if dup:
        return jsonify({"error": f"Room '{room_number}' already exists on the selected floor."}), 409

    try:
        with transaction() as conn:
            execute_db(
                """UPDATE rooms
                   SET floor_id = ?, room_number = ?, room_name = ?, department = ?,
                       category = ?, svg_element_id = ?, is_restricted = ?, description = ?
                   WHERE id = ?;""",
                (floor_id, room_number, room_name, department, category, svg_element_id, is_restricted, description, room_id),
                commit=False,
                db=conn,
            )
            execute_db(
                "UPDATE navigation_nodes SET is_restricted = ? WHERE room_id = ?;",
                (is_restricted, room_id),
                commit=False,
                db=conn,
            )
    except DatabaseIntegrityError as exc:
        return jsonify({"error": f"Constraint conflict while updating room: {exc}"}), 409

    updated = query_db("SELECT * FROM rooms WHERE id = ?;", (room_id,), one=True)
    return jsonify({"status": "updated", "room": dict(updated)}), 200


@admin_bp.route("/api/admin/floors", methods=["GET", "POST"])
@admin_required
def admin_floors():
    if request.method == "GET":
        rows = [
            dict(r)
            for r in query_db(
                """SELECT f.id, f.building_id, b.building_name, b.building_code,
                          f.floor_number, f.floor_name, f.map_path,
                          (SELECT COUNT(*) FROM rooms r WHERE r.floor_id = f.id) AS room_count,
                          (SELECT COUNT(*) FROM facilities fac WHERE fac.floor_id = f.id) AS facility_count,
                          (SELECT COUNT(*) FROM navigation_nodes n WHERE n.floor_id = f.id) AS node_count
                   FROM floors f
                   JOIN buildings b ON f.building_id = b.id
                   ORDER BY f.floor_number ASC;"""
            )
        ]
        return jsonify({"count": len(rows), "floors": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        raw_bld = payload.get("building_id")
        if raw_bld is None or raw_bld == "":
            first_bld = query_db("SELECT id FROM buildings ORDER BY id ASC LIMIT 1;", one=True)
            if not first_bld:
                return jsonify({"error": "No building exists in database."}), 400
            building_id = int(first_bld["id"])
        else:
            building_id = _parse_int_field(raw_bld, "building_id", min_val=1)
        floor_number = _parse_int_field(payload.get("floor_number"), "floor_number", min_val=-20, max_val=100)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    floor_name = str(payload.get("floor_name") or "").strip()
    map_path = str(payload.get("map_path") or "").strip() or None

    if not floor_name:
        return jsonify({"error": "floor_name is required."}), 400
    if map_path and (".." in map_path or map_path.startswith("/") or map_path.startswith("\\")):
        return jsonify({"error": "map_path must be a safe relative path inside static/."}), 400

    bld = query_db("SELECT id FROM buildings WHERE id = ?;", (building_id,), one=True)
    if not bld:
        return jsonify({"error": f"Building with ID {building_id} does not exist."}), 404

    try:
        fid, _ = execute_db(
            "INSERT INTO floors (building_id, floor_number, floor_name, map_path) VALUES (?, ?, ?, ?);",
            (building_id, floor_number, floor_name, map_path),
        )
    except DatabaseIntegrityError:
        return jsonify({"error": "A floor with this floor_number or floor_name already exists in the building."}), 409

    created = query_db("SELECT * FROM floors WHERE id = ?;", (fid,), one=True)
    return jsonify({"status": "created", "floor": dict(created)}), 201


@admin_bp.route("/api/admin/floors/<int:floor_id>", methods=["PUT", "PATCH"])
@admin_required
def admin_floor_detail(floor_id: int):
    existing = query_db("SELECT * FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not existing:
        return jsonify({"error": "Floor not found.", "floor_id": floor_id}), 404

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_number = _parse_int_field(payload.get("floor_number", existing["floor_number"]), "floor_number", min_val=-20, max_val=100)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    floor_name = str(payload.get("floor_name", existing["floor_name"])).strip()
    if not floor_name:
        return jsonify({"error": "floor_name cannot be empty."}), 400
    map_path = (
        str(payload["map_path"]).strip() or None
        if "map_path" in payload
        else existing["map_path"]
    )
    if map_path and (".." in map_path or map_path.startswith("/") or map_path.startswith("\\")):
        return jsonify({"error": "map_path must be a safe relative path inside static/."}), 400

    try:
        execute_db(
            "UPDATE floors SET floor_number = ?, floor_name = ?, map_path = ? WHERE id = ?;",
            (floor_number, floor_name, map_path, floor_id),
        )
    except DatabaseIntegrityError:
        return jsonify({"error": "Duplicate floor_number or floor_name on this building."}), 409

    updated = query_db("SELECT * FROM floors WHERE id = ?;", (floor_id,), one=True)
    return jsonify({"status": "updated", "floor": dict(updated)}), 200


@admin_bp.route("/api/admin/nodes", methods=["GET", "POST"])
@admin_required
def admin_nodes():
    if request.method == "GET":
        floor_id = request.args.get("floor_id", type=int)
        sql = """
            SELECT n.id, n.floor_id, f.floor_number, f.floor_name,
                   n.node_type, n.x_coord, n.y_coord, n.room_id, n.facility_id,
                   n.staircase_id, COALESCE(n.is_restricted, 0) AS is_restricted, n.label
            FROM navigation_nodes n
            JOIN floors f ON n.floor_id = f.id
        """
        args = []
        if floor_id is not None:
            sql += " WHERE n.floor_id = ?"
            args.append(floor_id)
        sql += " ORDER BY f.floor_number ASC, n.id ASC;"
        rows = [dict(r) for r in query_db(sql, args)]
        return jsonify({"count": len(rows), "nodes": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id"), "floor_id", min_val=1)
        x_coord = _parse_float_field(payload.get("x_coord"), "x_coord", min_val=0.0, max_val=10000.0)
        y_coord = _parse_float_field(payload.get("y_coord"), "y_coord", min_val=0.0, max_val=10000.0)
        room_id = _parse_int_field(payload["room_id"], "room_id", min_val=1) if payload.get("room_id") not in (None, "") else None
        facility_id = _parse_int_field(payload["facility_id"], "facility_id", min_val=1) if payload.get("facility_id") not in (None, "") else None
        staircase_id = _parse_int_field(payload["staircase_id"], "staircase_id", min_val=1) if payload.get("staircase_id") not in (None, "") else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    node_type = str(payload.get("node_type") or "corridor_waypoint").strip()
    is_restricted = 1 if payload.get("is_restricted") else 0
    label = str(payload.get("label") or "").strip() or None

    if node_type not in ALLOWED_NODE_TYPES:
        return jsonify({"error": f"Invalid node_type '{node_type}'."}), 400

    try:
        nid, _ = execute_db(
            """INSERT INTO navigation_nodes
               (floor_id, node_type, x_coord, y_coord, room_id, facility_id, staircase_id, is_restricted, label)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);""",
            (floor_id, node_type, x_coord, y_coord, room_id, facility_id, staircase_id, is_restricted, label),
        )
    except DatabaseIntegrityError as exc:
        return jsonify({"error": f"Invalid foreign key or constraint on navigation node: {exc}"}), 400

    created = query_db("SELECT * FROM navigation_nodes WHERE id = ?;", (nid,), one=True)
    return jsonify({"status": "created", "node": dict(created)}), 201


@admin_bp.route("/api/admin/nodes/<int:node_id>", methods=["PUT", "PATCH", "DELETE"])
@admin_required
def admin_node_detail(node_id: int):
    existing = query_db("SELECT * FROM navigation_nodes WHERE id = ?;", (node_id,), one=True)
    if not existing:
        return jsonify({"error": "Navigation node not found.", "node_id": node_id}), 404

    if request.method == "DELETE":
        execute_db("DELETE FROM navigation_nodes WHERE id = ?;", (node_id,))
        return jsonify({"status": "deleted", "node_id": node_id}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    node_type = str(payload.get("node_type", existing["node_type"])).strip()
    if node_type not in ALLOWED_NODE_TYPES:
        return jsonify({"error": f"Invalid node_type '{node_type}'."}), 400
    try:
        x_coord = _parse_float_field(payload.get("x_coord", existing["x_coord"]), "x_coord", min_val=0.0, max_val=10000.0)
        y_coord = _parse_float_field(payload.get("y_coord", existing["y_coord"]), "y_coord", min_val=0.0, max_val=10000.0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    is_restricted = (
        (1 if payload["is_restricted"] else 0)
        if "is_restricted" in payload
        else int(existing["is_restricted"] or 0)
    )
    label = str(payload["label"]).strip() or None if "label" in payload else existing["label"]

    execute_db(
        "UPDATE navigation_nodes SET node_type = ?, x_coord = ?, y_coord = ?, is_restricted = ?, label = ? WHERE id = ?;",
        (node_type, x_coord, y_coord, is_restricted, label, node_id),
    )
    updated = query_db("SELECT * FROM navigation_nodes WHERE id = ?;", (node_id,), one=True)
    return jsonify({"status": "updated", "node": dict(updated)}), 200


@admin_bp.route("/api/admin/edges", methods=["GET", "POST"])
@admin_required
def admin_edges():
    if request.method == "GET":
        floor_id = request.args.get("floor_id", type=int)
        blocked_only = request.args.get("blocked_only", type=int)
        edge_type = (request.args.get("edge_type") or "").strip()

        sql = """
            SELECT e.id, e.start_node_id, e.end_node_id, e.distance_metres, e.edge_type,
                   e.is_blocked, e.is_verified, COALESCE(e.connection_verified, 1) AS connection_verified,
                   n1.label AS start_label, n1.floor_id AS from_floor_id, f1.floor_name AS from_floor_name,
                   n2.label AS end_label, n2.floor_id AS to_floor_id, f2.floor_name AS to_floor_name
            FROM navigation_edges e
            JOIN navigation_nodes n1 ON e.start_node_id = n1.id
            JOIN floors f1 ON n1.floor_id = f1.id
            JOIN navigation_nodes n2 ON e.end_node_id = n2.id
            JOIN floors f2 ON n2.floor_id = f2.id
            WHERE 1=1
        """
        args = []
        if floor_id is not None:
            sql += " AND (n1.floor_id = ? OR n2.floor_id = ?)"
            args.extend([floor_id, floor_id])
        if blocked_only:
            sql += " AND e.is_blocked = 1"
        if edge_type:
            sql += " AND e.edge_type = ?"
            args.append(edge_type)
        sql += " ORDER BY e.is_blocked DESC, e.id ASC LIMIT 500;"
        rows = [dict(r) for r in query_db(sql, args)]
        return jsonify({"count": len(rows), "edges": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        u_id = _parse_int_field(payload.get("start_node_id"), "start_node_id", min_val=1)
        v_id = _parse_int_field(payload.get("end_node_id"), "end_node_id", min_val=1)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    edge_type = str(payload.get("edge_type") or "corridor").strip()
    is_blocked = 1 if payload.get("is_blocked") else 0
    is_verified = 1 if payload.get("is_verified") else 0
    conn_verified = 1 if payload.get("connection_verified", True) else 0

    if u_id == v_id:
        return jsonify({"error": "Self-loop edges (start_node_id == end_node_id) are not allowed."}), 400
    if edge_type not in ALLOWED_EDGE_TYPES:
        return jsonify({"error": f"Invalid edge_type '{edge_type}'."}), 400

    n1 = query_db("SELECT id, x_coord, y_coord FROM navigation_nodes WHERE id = ?;", (u_id,), one=True)
    n2 = query_db("SELECT id, x_coord, y_coord FROM navigation_nodes WHERE id = ?;", (v_id,), one=True)
    if not n1 or not n2:
        return jsonify({"error": "One or both navigation nodes do not exist."}), 404

    dup = query_db(
        """SELECT id FROM navigation_edges
           WHERE (start_node_id = ? AND end_node_id = ?) OR (start_node_id = ? AND end_node_id = ?);""",
        (u_id, v_id, v_id, u_id),
        one=True,
    )
    if dup:
        return jsonify({"error": f"Connection already exists between nodes {u_id} and {v_id} (Edge #{dup['id']})."}), 409

    raw_dist = payload.get("distance_metres")
    if raw_dist is not None and str(raw_dist) != "":
        try:
            dist = _parse_float_field(raw_dist, "distance_metres", min_val=0.01, max_val=100000.0)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    else:
        scale_row = query_db("SELECT setting_value FROM navigation_settings WHERE setting_key = 'map_coordinate_scale';", one=True)
        scale = float(scale_row["setting_value"]) if scale_row else 1.0
        dist = round(max(1.0, math.hypot(n2["x_coord"] - n1["x_coord"], n2["y_coord"] - n1["y_coord"]) * scale), 2)

    eid, _ = execute_db(
        """INSERT INTO navigation_edges
           (start_node_id, end_node_id, distance_metres, edge_type, is_blocked, is_verified, connection_verified)
           VALUES (?, ?, ?, ?, ?, ?, ?);""",
        (u_id, v_id, dist, edge_type, is_blocked, is_verified, conn_verified),
    )
    created = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (eid,), one=True)
    return jsonify({"status": "created", "edge": dict(created)}), 201


@admin_bp.route("/api/admin/edges/<int:edge_id>", methods=["PUT", "PATCH", "DELETE"])
@admin_required
def admin_edge_detail(edge_id: int):
    existing = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    if not existing:
        return jsonify({"error": "Navigation edge not found.", "edge_id": edge_id}), 404

    if request.method == "DELETE":
        execute_db("DELETE FROM navigation_edges WHERE id = ?;", (edge_id,))
        return jsonify({"status": "deleted", "edge_id": edge_id}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        dist = _parse_float_field(payload.get("distance_metres", existing["distance_metres"]), "distance_metres", min_val=0.01, max_val=100000.0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    edge_type = str(payload.get("edge_type", existing["edge_type"])).strip()
    if edge_type not in ALLOWED_EDGE_TYPES:
        return jsonify({"error": f"Invalid edge_type '{edge_type}'."}), 400
    is_blocked = (1 if payload["is_blocked"] else 0) if "is_blocked" in payload else int(existing["is_blocked"])
    is_verified = (1 if payload["is_verified"] else 0) if "is_verified" in payload else int(existing["is_verified"])
    conn_ver = (
        (1 if payload["connection_verified"] else 0)
        if "connection_verified" in payload
        else int(existing["connection_verified"] if "connection_verified" in existing.keys() else 1)
    )

    execute_db(
        """UPDATE navigation_edges
           SET distance_metres = ?, edge_type = ?, is_blocked = ?, is_verified = ?, connection_verified = ?
           WHERE id = ?;""",
        (dist, edge_type, is_blocked, is_verified, conn_ver, edge_id),
    )
    updated = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    return jsonify({"status": "updated", "edge": dict(updated)}), 200


@admin_bp.route("/api/admin/edges/<int:edge_id>/block", methods=["PATCH", "POST"])
@admin_required
def admin_toggle_edge_block(edge_id: int):
    """Dedicated endpoint to block or unblock a corridor/staircase path."""
    existing = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    if not existing:
        return jsonify({"error": "Navigation edge not found.", "edge_id": edge_id}), 404

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    if "is_blocked" in payload:
        new_blocked = 1 if payload["is_blocked"] else 0
    else:
        new_blocked = 0 if existing["is_blocked"] else 1

    execute_db("UPDATE navigation_edges SET is_blocked = ? WHERE id = ?;", (new_blocked, edge_id))
    updated = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (edge_id,), one=True)
    return jsonify({"status": "updated", "is_blocked": bool(new_blocked), "edge": dict(updated)}), 200


@admin_bp.route("/api/admin/staircases", methods=["GET", "POST"])
@admin_required
def admin_staircases():
    if request.method == "GET":
        stairs = [
            dict(r)
            for r in query_db(
                """SELECT s.id, s.stair_code, s.floor_id, f.floor_number, f.floor_name,
                          s.entry_node_id, s.landing_node_id, s.x_coord, s.y_coord,
                          s.label, s.connects_to_floors, s.is_verified
                   FROM staircases s
                   JOIN floors f ON s.floor_id = f.id
                   ORDER BY s.stair_code ASC, f.floor_number ASC;"""
            )
        ]
        links = [
            dict(r)
            for r in query_db(
                """SELECT e.id AS edge_id, e.start_node_id, e.end_node_id,
                          e.distance_metres, e.is_blocked, e.is_verified,
                          COALESCE(e.connection_verified, 1) AS connection_verified,
                          s1.stair_code AS from_stair_code, f1.floor_name AS from_floor_name, f1.floor_number AS from_floor_number,
                          s2.stair_code AS to_stair_code, f2.floor_name AS to_floor_name, f2.floor_number AS to_floor_number
                   FROM navigation_edges e
                   JOIN navigation_nodes n1 ON e.start_node_id = n1.id
                   JOIN floors f1 ON n1.floor_id = f1.id
                   LEFT JOIN staircases s1 ON n1.staircase_id = s1.id
                   JOIN navigation_nodes n2 ON e.end_node_id = n2.id
                   JOIN floors f2 ON n2.floor_id = f2.id
                   LEFT JOIN staircases s2 ON n2.staircase_id = s2.id
                   WHERE e.edge_type = 'staircase'
                   ORDER BY f1.floor_number ASC, e.id ASC;"""
            )
        ]
        return jsonify({"staircases": stairs, "staircase_links": links}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    stair_code = str(payload.get("stair_code") or "").strip()
    if not stair_code:
        return jsonify({"error": "stair_code is required."}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id"), "floor_id", min_val=1)
        x_coord = _parse_float_field(payload.get("x_coord"), "x_coord", min_val=0.0, max_val=10000.0)
        y_coord = _parse_float_field(payload.get("y_coord"), "y_coord", min_val=0.0, max_val=10000.0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    label = str(payload.get("label") or "Stairs").strip()
    connects_to = str(payload.get("connects_to_floors") or "").strip() or None
    is_verified = 1 if payload.get("is_verified") else 0

    dup = query_db(
        "SELECT id FROM staircases WHERE stair_code = ? AND floor_id = ?;",
        (stair_code, floor_id),
        one=True,
    )
    if dup:
        return jsonify({"error": f"Staircase '{stair_code}' already exists on this floor."}), 409

    try:
        with transaction() as conn:
            sid, _ = execute_db(
                """INSERT INTO staircases (stair_code, floor_id, x_coord, y_coord, label, connects_to_floors, is_verified)
                   VALUES (?, ?, ?, ?, ?, ?, ?);""",
                (stair_code, floor_id, x_coord, y_coord, label, connects_to, is_verified),
                commit=False,
                db=conn,
            )
            e_nid, _ = execute_db(
                """INSERT INTO navigation_nodes (floor_id, node_type, x_coord, y_coord, staircase_id, label)
                   VALUES (?, 'stair_entry', ?, ?, ?, ?);""",
                (floor_id, x_coord, y_coord, sid, f"{stair_code} Entry"),
                commit=False,
                db=conn,
            )
            l_nid, _ = execute_db(
                """INSERT INTO navigation_nodes (floor_id, node_type, x_coord, y_coord, staircase_id, label)
                   VALUES (?, 'stair_landing', ?, ?, ?, ?);""",
                (floor_id, x_coord, y_coord, sid, f"{stair_code} Landing ({label})"),
                commit=False,
                db=conn,
            )
            execute_db(
                "UPDATE staircases SET entry_node_id = ?, landing_node_id = ? WHERE id = ?;",
                (e_nid, l_nid, sid),
                commit=False,
                db=conn,
            )
            execute_db(
                """INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres, edge_type, is_verified, connection_verified)
                   VALUES (?, ?, 1.0, 'corridor', 0, 1);""",
                (e_nid, l_nid),
                commit=False,
                db=conn,
            )
    except DatabaseIntegrityError as exc:
        return jsonify({"error": f"Database constraint error creating staircase: {exc}"}), 409

    created = query_db("SELECT * FROM staircases WHERE id = ?;", (sid,), one=True)
    return jsonify({"status": "created", "staircase": dict(created)}), 201


@admin_bp.route("/api/admin/staircases/<int:stair_id>", methods=["PUT", "PATCH"])
@admin_required
def admin_staircase_detail(stair_id: int):
    existing = query_db("SELECT * FROM staircases WHERE id = ?;", (stair_id,), one=True)
    if not existing:
        return jsonify({"error": "Staircase not found.", "stair_id": stair_id}), 404

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    label = str(payload.get("label", existing["label"])).strip()
    connects_to = (
        str(payload["connects_to_floors"]).strip() or None
        if "connects_to_floors" in payload
        else existing["connects_to_floors"]
    )
    is_verified = (1 if payload["is_verified"] else 0) if "is_verified" in payload else int(existing["is_verified"])

    execute_db(
        "UPDATE staircases SET label = ?, connects_to_floors = ?, is_verified = ? WHERE id = ?;",
        (label, connects_to, is_verified, stair_id),
    )
    updated = query_db("SELECT * FROM staircases WHERE id = ?;", (stair_id,), one=True)
    return jsonify({"status": "updated", "staircase": dict(updated)}), 200


@admin_bp.route("/api/admin/staircase-links", methods=["POST"])
@admin_required
def admin_create_staircase_link():
    """Create or update an inter-floor staircase connection between two staircase records."""
    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        from_stair_id = _parse_int_field(payload.get("from_staircase_id"), "from_staircase_id", min_val=1)
        to_stair_id = _parse_int_field(payload.get("to_staircase_id"), "to_staircase_id", min_val=1)
        distance = _parse_float_field(payload.get("distance_metres", 100.0), "distance_metres", min_val=0.1, max_val=100000.0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    conn_verified = 1 if payload.get("connection_verified", True) else 0
    dist_verified = 1 if payload.get("is_verified", False) else 0

    if from_stair_id == to_stair_id:
        return jsonify({"error": "Cannot connect a staircase landing to itself."}), 400

    s1 = query_db("SELECT * FROM staircases WHERE id = ?;", (from_stair_id,), one=True)
    s2 = query_db("SELECT * FROM staircases WHERE id = ?;", (to_stair_id,), one=True)
    if not s1 or not s2:
        return jsonify({"error": "One or both staircase records not found."}), 404
    if s1["floor_id"] == s2["floor_id"]:
        return jsonify({"error": "Inter-floor staircase links must connect different floors."}), 400
    if not s1["landing_node_id"] or not s2["landing_node_id"]:
        return jsonify({"error": "Staircase records are missing landing_node_id."}), 400

    u_id, v_id = int(s1["landing_node_id"]), int(s2["landing_node_id"])
    existing = query_db(
        """SELECT id FROM navigation_edges
           WHERE (start_node_id = ? AND end_node_id = ?) OR (start_node_id = ? AND end_node_id = ?);""",
        (u_id, v_id, v_id, u_id),
        one=True,
    )
    if existing:
        execute_db(
            """UPDATE navigation_edges
               SET distance_metres = ?, edge_type = 'staircase', is_verified = ?, connection_verified = ?
               WHERE id = ?;""",
            (distance, dist_verified, conn_verified, existing["id"]),
        )
        updated = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (existing["id"],), one=True)
        return jsonify({"status": "updated", "edge": dict(updated)}), 200

    eid, _ = execute_db(
        """INSERT INTO navigation_edges
           (start_node_id, end_node_id, distance_metres, edge_type, is_blocked, is_verified, connection_verified)
           VALUES (?, ?, ?, 'staircase', 0, ?, ?);""",
        (u_id, v_id, distance, dist_verified, conn_verified),
    )
    created = query_db("SELECT * FROM navigation_edges WHERE id = ?;", (eid,), one=True)
    return jsonify({"status": "created", "edge": dict(created)}), 201


@admin_bp.route("/api/admin/categories", methods=["GET", "POST"])
@admin_required
def admin_categories():
    """View room & facility categories and manage custom sub-category labels in settings."""
    custom_row = query_db(
        "SELECT setting_value FROM navigation_settings WHERE setting_key = 'custom_department_tags';",
        one=True,
    )
    custom_tags = []
    if custom_row and custom_row["setting_value"]:
        try:
            custom_tags = json.loads(custom_row["setting_value"])
        except Exception:
            custom_tags = []

    if request.method == "GET":
        return jsonify({
            "room_categories": ALLOWED_ROOM_CATEGORIES,
            "facility_categories": ALLOWED_FACILITY_CATEGORIES,
            "custom_department_tags": custom_tags,
        }), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    new_tag = str(payload.get("tag") or "").strip()
    if not new_tag or len(new_tag) > 80:
        return jsonify({"error": "Category/department tag must be 1–80 characters."}), 400
    if new_tag not in custom_tags:
        custom_tags.append(new_tag)
    execute_db(
        """INSERT INTO navigation_settings (setting_key, setting_value, setting_type, description)
           VALUES ('custom_department_tags', ?, 'json', 'Admin-defined custom department/category labels.')
           ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value, updated_at = CURRENT_TIMESTAMP;""",
        (json.dumps(custom_tags),),
    )
    return jsonify({"status": "updated", "custom_department_tags": custom_tags}), 200


@admin_bp.route("/api/admin/facilities", methods=["GET", "POST"])
@admin_required
def admin_facilities():
    if request.method == "GET":
        floor_id = request.args.get("floor_id", type=int)
        sql = """
            SELECT fac.id, fac.floor_id, f.floor_number, f.floor_name,
                   fac.facility_name, fac.category, fac.svg_element_id,
                   fac.x_coord, fac.y_coord, fac.description
            FROM facilities fac
            JOIN floors f ON fac.floor_id = f.id
        """
        args = []
        if floor_id is not None:
            sql += " WHERE fac.floor_id = ?"
            args.append(floor_id)
        sql += " ORDER BY f.floor_number ASC, fac.facility_name ASC;"
        rows = [dict(r) for r in query_db(sql, args)]
        return jsonify({"count": len(rows), "facilities": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id"), "floor_id", min_val=1)
        x_raw = payload.get("x_coord")
        y_raw = payload.get("y_coord")
        x_coord = _parse_float_field(x_raw, "x_coord", min_val=0.0, max_val=10000.0) if x_raw not in (None, "") else None
        y_coord = _parse_float_field(y_raw, "y_coord", min_val=0.0, max_val=10000.0) if y_raw not in (None, "") else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    facility_name = str(payload.get("facility_name") or "").strip()
    category = str(payload.get("category") or "Other").strip()
    svg_element_id = str(payload.get("svg_element_id") or "").strip() or None
    description = str(payload.get("description") or "").strip() or None

    if not facility_name:
        return jsonify({"error": "facility_name is required."}), 400
    if category not in ALLOWED_FACILITY_CATEGORIES:
        return jsonify({"error": f"Invalid facility category '{category}'."}), 400

    floor = query_db("SELECT id FROM floors WHERE id = ?;", (floor_id,), one=True)
    if not floor:
        return jsonify({"error": "Selected floor does not exist."}), 404

    try:
        with transaction() as conn:
            fac_id, _ = execute_db(
                """INSERT INTO facilities (floor_id, facility_name, category, svg_element_id, x_coord, y_coord, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?);""",
                (floor_id, facility_name, category, svg_element_id, x_coord, y_coord, description),
                commit=False,
                db=conn,
            )
            if x_coord is not None and y_coord is not None:
                f_nid, _ = execute_db(
                    """INSERT INTO navigation_nodes (floor_id, node_type, x_coord, y_coord, facility_id, label)
                       VALUES (?, 'facility_entrance', ?, ?, ?, ?);""",
                    (floor_id, x_coord, y_coord, fac_id, facility_name),
                    commit=False,
                    db=conn,
                )
                corr_nodes = query_db(
                    """SELECT id, x_coord, y_coord FROM navigation_nodes
                       WHERE floor_id = ? AND node_type IN ('corridor_waypoint', 'corridor_intersection')
                         AND COALESCE(is_restricted, 0) = 0;""",
                    (floor_id,),
                    db=conn,
                )
                if corr_nodes:
                    nearest = min(corr_nodes, key=lambda c: math.hypot(c["x_coord"] - x_coord, c["y_coord"] - y_coord))
                    dist = round(max(1.0, math.hypot(nearest["x_coord"] - x_coord, nearest["y_coord"] - y_coord)), 2)
                    execute_db(
                        """INSERT INTO navigation_edges (start_node_id, end_node_id, distance_metres, edge_type, is_verified, connection_verified)
                           VALUES (?, ?, ?, 'corridor', 0, 1);""",
                        (f_nid, nearest["id"], dist),
                        commit=False,
                        db=conn,
                    )
    except DatabaseIntegrityError as exc:
        return jsonify({"error": f"Constraint error creating facility: {exc}"}), 409

    created = query_db("SELECT * FROM facilities WHERE id = ?;", (fac_id,), one=True)
    return jsonify({"status": "created", "facility": dict(created)}), 201


@admin_bp.route("/api/admin/facilities/<int:fac_id>", methods=["PUT", "PATCH", "DELETE"])
@admin_required
def admin_facility_detail(fac_id: int):
    existing = query_db("SELECT * FROM facilities WHERE id = ?;", (fac_id,), one=True)
    if not existing:
        return jsonify({"error": "Facility not found.", "facility_id": fac_id}), 404

    if request.method == "DELETE":
        with transaction() as conn:
            execute_db("DELETE FROM navigation_nodes WHERE facility_id = ?;", (fac_id,), commit=False, db=conn)
            execute_db("DELETE FROM facilities WHERE id = ?;", (fac_id,), commit=False, db=conn)
        return jsonify({"status": "deleted", "facility_id": fac_id}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        floor_id = _parse_int_field(payload.get("floor_id", existing["floor_id"]), "floor_id", min_val=1)
        x_coord = (
            (_parse_float_field(payload["x_coord"], "x_coord", min_val=0.0, max_val=10000.0) if payload["x_coord"] not in (None, "") else None)
            if "x_coord" in payload
            else existing["x_coord"]
        )
        y_coord = (
            (_parse_float_field(payload["y_coord"], "y_coord", min_val=0.0, max_val=10000.0) if payload["y_coord"] not in (None, "") else None)
            if "y_coord" in payload
            else existing["y_coord"]
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    facility_name = str(payload.get("facility_name", existing["facility_name"])).strip()
    if not facility_name:
        return jsonify({"error": "facility_name cannot be empty."}), 400
    category = str(payload.get("category", existing["category"])).strip()
    if category not in ALLOWED_FACILITY_CATEGORIES:
        return jsonify({"error": f"Invalid facility category '{category}'."}), 400
    svg_element_id = (
        str(payload["svg_element_id"]).strip() or None
        if "svg_element_id" in payload
        else existing["svg_element_id"]
    )
    description = (
        str(payload["description"]).strip() or None
        if "description" in payload
        else existing["description"]
    )

    with transaction() as conn:
        execute_db(
            """UPDATE facilities
               SET floor_id = ?, facility_name = ?, category = ?, svg_element_id = ?,
                   x_coord = ?, y_coord = ?, description = ?
               WHERE id = ?;""",
            (floor_id, facility_name, category, svg_element_id, x_coord, y_coord, description, fac_id),
            commit=False,
            db=conn,
        )
        if x_coord is not None and y_coord is not None:
            execute_db(
                "UPDATE navigation_nodes SET floor_id = ?, x_coord = ?, y_coord = ?, label = ? WHERE facility_id = ?;",
                (floor_id, x_coord, y_coord, facility_name, fac_id),
                commit=False,
                db=conn,
            )

    updated = query_db("SELECT * FROM facilities WHERE id = ?;", (fac_id,), one=True)
    return jsonify({"status": "updated", "facility": dict(updated)}), 200


@admin_bp.route("/api/admin/settings", methods=["GET", "PUT", "PATCH"])
@admin_required
def admin_settings():
    if request.method == "GET":
        rows = [
            dict(r)
            for r in query_db(
                "SELECT setting_key, setting_value, setting_type, description, updated_at FROM navigation_settings ORDER BY setting_key ASC;"
            )
        ]
        return jsonify({"settings": rows}), 200

    try:
        payload = get_json_object()
    except TypeError as exc:
        return jsonify({"error": str(exc)}), 400
    updates = payload.get("settings") if isinstance(payload.get("settings"), dict) else payload

    allowed_numeric = {
        "map_coordinate_scale": (0.001, 100.0, "float"),
        "walking_speed_mps": (0.3, 5.0, "float"),
        "stair_penalty_seconds": (0.0, 300.0, "float"),
        "elevator_wait_seconds": (0.0, 300.0, "float"),
        "max_route_search_limit": (1, 50, "int"),
        "k_shortest_paths_count": (1, 20, "int"),
    }

    parsed_updates = []
    new_scale = None
    for key, (min_v, max_v, stype) in allowed_numeric.items():
        if key in updates and updates[key] is not None and str(updates[key]) != "":
            try:
                if stype == "float":
                    val = _parse_float_field(updates[key], key, min_val=float(min_v), max_val=float(max_v))
                else:
                    val = _parse_int_field(updates[key], key, min_val=int(min_v), max_val=int(max_v))
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            parsed_updates.append((key, str(val), stype))
            if key == "map_coordinate_scale":
                new_scale = float(val)

    with transaction() as conn:
        for key, str_val, stype in parsed_updates:
            execute_db(
                """INSERT INTO navigation_settings (setting_key, setting_value, setting_type, updated_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value, updated_at = CURRENT_TIMESTAMP;""",
                (key, str_val, stype),
                commit=False,
                db=conn,
            )

        if payload.get("recalculate_corridor_distances") and new_scale is not None:
            mark_verified = 1 if payload.get("mark_corridors_verified") else 0
            corridor_edges = query_db(
                """SELECT e.id, n1.x_coord AS x1, n1.y_coord AS y1, n2.x_coord AS x2, n2.y_coord AS y2
                   FROM navigation_edges e
                   JOIN navigation_nodes n1 ON e.start_node_id = n1.id
                   JOIN navigation_nodes n2 ON e.end_node_id = n2.id
                   WHERE e.edge_type = 'corridor' AND n1.floor_id = n2.floor_id;""",
                db=conn,
            )
            for ce in corridor_edges:
                raw_svg_dist = math.hypot(ce["x2"] - ce["x1"], ce["y2"] - ce["y1"])
                scaled = round(max(0.5, raw_svg_dist * new_scale), 2)
                execute_db(
                    "UPDATE navigation_edges SET distance_metres = ?, is_verified = ? WHERE id = ?;",
                    (scaled, mark_verified, ce["id"]),
                    commit=False,
                    db=conn,
                )

    rows = [
        dict(r)
        for r in query_db("SELECT setting_key, setting_value, setting_type, description FROM navigation_settings ORDER BY setting_key ASC;")
    ]
    return jsonify({"status": "updated", "settings": rows}), 200


@admin_bp.route("/api/admin/validate-graph", methods=["GET"])
@admin_required
def validate_navigation_graph():
    """
    Audit the navigation graph for connectivity, orphan nodes, unmapped rooms,
    restricted-zone isolation, blocked paths, unverified staircases, and SVG hashes.
    """
    graph = load_navigation_graph()

    public_node_ids = [nid for nid, n in graph.nodes.items() if not n.is_restricted]
    visited: Set[int] = set()
    components: List[Set[int]] = []

    for nid in public_node_ids:
        if nid in visited:
            continue
        comp: Set[int] = set()
        q = deque([nid])
        visited.add(nid)
        while q:
            curr = q.popleft()
            comp.add(curr)
            for nbr_id, _ in graph.neighbors(
                curr,
                include_blocked=False,
                include_restricted=False,
                include_unverified_connections=False,
            ):
                if nbr_id not in visited:
                    visited.add(nbr_id)
                    q.append(nbr_id)
        components.append(comp)

    components.sort(key=len, reverse=True)
    main_component = components[0] if components else set()

    orphan_nodes = [
        {"id": nid, "label": n.label, "floor_name": n.floor_name, "node_type": n.node_type}
        for nid, n in graph.nodes.items()
        if len(graph.adjacency.get(nid, [])) == 0
    ]

    all_rooms = query_db(
        """SELECT r.id, r.room_number, r.room_name, COALESCE(r.is_restricted, 0) AS is_restricted,
                  f.floor_name, f.floor_number
           FROM rooms r
           JOIN floors f ON r.floor_id = f.id
           ORDER BY f.floor_number ASC, r.room_number ASC;"""
    )
    unmapped_rooms = []
    disconnected_public_rooms = []
    restricted_rooms = []

    for rm in all_rooms:
        if rm["is_restricted"]:
            restricted_rooms.append({
                "id": rm["id"],
                "room_number": rm["room_number"],
                "room_name": rm["room_name"],
                "floor_name": rm["floor_name"],
            })
            continue
        entry_nodes = graph.get_room_entry_nodes(rm["id"], include_restricted=False)
        if not entry_nodes:
            unmapped_rooms.append({
                "id": rm["id"],
                "room_number": rm["room_number"],
                "room_name": rm["room_name"],
                "floor_name": rm["floor_name"],
            })
        elif not any(en in main_component for en in entry_nodes):
            disconnected_public_rooms.append({
                "id": rm["id"],
                "room_number": rm["room_number"],
                "room_name": rm["room_name"],
                "floor_name": rm["floor_name"],
                "reason": "Floor staircase connection awaits physical verification or path is blocked.",
            })

    blocked_edges = [
        {"id": e.id, "start_node_id": e.start_node_id, "end_node_id": e.end_node_id, "edge_type": e.edge_type}
        for e in graph.edges.values()
        if e.is_blocked
    ]
    unverified_stair_edges = [
        {
            "id": e.id,
            "from": graph.nodes[e.start_node_id].label,
            "from_floor": graph.nodes[e.start_node_id].floor_name,
            "to": graph.nodes[e.end_node_id].label,
            "to_floor": graph.nodes[e.end_node_id].floor_name,
        }
        for e in graph.edges.values()
        if not e.connection_verified
    ]

    maps_folder = current_app.config.get("MAPS_FOLDER", BaseConfig.MAPS_FOLDER)
    svg_checks = []
    all_svgs_intact = True
    for fname, expected_hash in EXPECTED_SVG_HASHES.items():
        fpath = maps_folder / fname
        if not fpath.exists():
            all_svgs_intact = False
            svg_checks.append({"file": fname, "intact": False, "status": "MISSING"})
        else:
            actual = hashlib.sha256(fpath.read_bytes()).hexdigest()
            ok = actual == expected_hash
            if not ok:
                all_svgs_intact = False
            svg_checks.append({"file": fname, "intact": ok, "sha256": actual})

    return jsonify({
        "healthy": len(unmapped_rooms) == 0 and len(orphan_nodes) == 0 and all_svgs_intact,
        "total_nodes": len(graph.nodes),
        "total_edges": len(graph.edges),
        "connected_component_count": len(components),
        "main_component_node_count": len(main_component),
        "orphan_nodes": orphan_nodes,
        "unmapped_public_rooms": unmapped_rooms,
        "disconnected_public_rooms": disconnected_public_rooms,
        "restricted_rooms": restricted_rooms,
        "blocked_edges": blocked_edges,
        "unverified_staircase_connections": unverified_stair_edges,
        "all_original_svgs_intact": all_svgs_intact,
        "svg_integrity": svg_checks,
    }), 200
