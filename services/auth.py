"""
services/auth.py — Administrator Session & CSRF Security Helpers
================================================================
Provides session-based authentication and CSRF validation decorators for all
administrative pages (`/admin/*`) and mutating API endpoints (`/api/admin/*`,
`PATCH /api/navigation/edges/<id>`).
"""

from functools import wraps
import secrets
from flask import current_app, jsonify, redirect, request, session, url_for


def get_or_create_csrf_token() -> str:
    """Return the active session CSRF token, generating a 32-byte hex token if absent."""
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def is_admin_authenticated() -> bool:
    """Return True if the current Flask session belongs to an authenticated admin."""
    return bool(session.get("admin_id") and session.get("admin_username"))


def _wants_json_response() -> bool:
    if request.path.startswith("/api/"):
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.is_json


def get_json_object() -> dict:
    """Safely parse a JSON request body, returning a dict (or empty dict if absent) and raising TypeError if non-dict JSON."""
    if not request.is_json:
        return {}
    parsed = request.get_json(silent=True)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise TypeError("JSON request payload must be a JSON object.")
    return parsed


def validate_csrf() -> bool:
    """
    Validate CSRF token on mutating requests when WTF_CSRF_ENABLED is True.
    Checks `X-CSRF-Token` header, form field `csrf_token`, or JSON `csrf_token`.
    """
    if not current_app.config.get("WTF_CSRF_ENABLED", True):
        return True
    expected = session.get("csrf_token")
    if not expected:
        return False
    json_payload = request.get_json(silent=True) if request.is_json else None
    json_token = json_payload.get("csrf_token") if isinstance(json_payload, dict) else None
    supplied = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or json_token
    )
    if not supplied:
        return False
    return secrets.compare_digest(str(expected), str(supplied))


def admin_required(view_func):
    """
    Decorator ensuring only authenticated administrators can access the route.
    - Unauthenticated API calls receive HTTP 401 JSON.
    - Unauthenticated browser page requests redirect (302) to `/admin/login`.
    - Mutating requests (POST, PUT, PATCH, DELETE) also verify CSRF when enabled.
    """
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not is_admin_authenticated():
            if _wants_json_response():
                return jsonify({
                    "error": "Administrator authentication is required to access this resource.",
                    "code": "UNAUTHORIZED",
                }), 401
            return redirect(url_for("admin_bp.login_page", next=request.path))

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not validate_csrf():
                if _wants_json_response():
                    return jsonify({
                        "error": "Invalid or missing CSRF token.",
                        "code": "CSRF_INVALID",
                    }), 403
                return jsonify({"error": "Invalid or missing CSRF token."}), 403

        return view_func(*args, **kwargs)

    return wrapped
