"""
app.py — Application Factory
=============================
Entry point for the Smart College Indoor Navigation System.

Usage (Windows PowerShell)
--------------------------
    # Activate the virtual environment first (from the project root):
    ..\\.venv\\Scripts\\Activate.ps1

    # Development (auto-reload on file changes):
    $env:FLASK_ENV = "development"
    python app.py

    # Or via the Flask CLI:
    $env:FLASK_APP = "app.py"
    $env:FLASK_ENV = "development"
    flask run

    # Production (set a real secret key first):
    $env:FLASK_ENV        = "production"
    $env:COLLEGE_NAV_SECRET_KEY = "your-secure-random-key-here"
    python app.py

The factory pattern (create_app) keeps the application object out of the
module-level scope so tests can spin up isolated instances with custom config.
"""

import os
import logging
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from config import config_map, normalize_database_url, ProductionConfig, resolve_database_path


_default_log_level = "INFO" if os.getenv("FLASK_ENV", "").lower() == "production" else "DEBUG"
logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", _default_log_level).upper(), logging.INFO),
    format="[%(asctime)s] %(levelname)s in %(module)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(env: str | None = None) -> Flask:
    """
    Create and configure the Flask application.

    Parameters
    ----------
    env : str | None
        One of "development", "production", or "default".
        If None, reads the FLASK_ENV environment variable
        (defaults to "development" when unset).

    Returns
    -------
    Flask
        A fully configured Flask application instance.
    """

    if env is None:
        env = os.getenv("FLASK_ENV", "development").lower()

    cfg_class = config_map.get(env, config_map["default"])

    if env == "production":
        ProductionConfig.validate()

    logger.info("Starting College Navigation — env: %s, config: %s", env, cfg_class.__name__)

    app = Flask(
        __name__,
        template_folder=str(cfg_class.TEMPLATES_FOLDER),
        static_folder=str(cfg_class.STATIC_FOLDER),
    )

    app.config.from_object(cfg_class)
    app.config["_INITIAL_DATABASE_PATH"] = app.config.get("DATABASE_PATH")

    # Honor runtime DATABASE_URL (Neon PostgreSQL) or COLLEGE_NAV_DATABASE_PATH (local SQLite)
    runtime_db_url = normalize_database_url(os.getenv("DATABASE_URL"))
    if runtime_db_url:
        app.config["DATABASE_URL"] = runtime_db_url
        app.config["DB_BACKEND"] = "postgres"
    elif os.getenv("COLLEGE_NAV_DATABASE_PATH", "").strip():
        resolved_db = resolve_database_path()
        app.config["DATABASE_PATH"] = resolved_db
        app.config["DATABASE_DIR"] = resolved_db.parent
        app.config["_INITIAL_DATABASE_PATH"] = resolved_db
        app.config["DB_BACKEND"] = "sqlite"

    if env == "production":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    _ensure_directories(app)

    _register_extensions(app)

    _register_blueprints(app)

    _register_core_routes(app)

    _register_error_handlers(app)
    _register_security_headers(app)

    logger.info("Application factory complete — %d routes registered.", len(app.url_map._rules))

    return app


def _ensure_directories(app: Flask) -> None:
    """Create parent runtime directories without modifying or overwriting any database file."""
    dirs = [Path(app.config["MAPS_FOLDER"])]
    if app.config.get("DB_BACKEND") != "postgres":
        dirs.insert(0, Path(app.config["DATABASE_PATH"]).parent)
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    logger.debug("Runtime directories verified.")


def _register_extensions(app: Flask) -> None:
    """
    Initialise Flask extensions and database handlers.
    Binds database connection lifecycle (close_db on teardown) to the app.
    """
    import database
    database.init_app(app)


def _register_blueprints(app: Flask) -> None:
    """Import and register all application Blueprints."""
    from routes.floor_routes import floor_bp
    from routes.navigation_routes import navigation_bp
    from routes.admin_routes import admin_bp

    for blueprint in (floor_bp, navigation_bp, admin_bp):
        app.register_blueprint(blueprint)
        logger.debug("Blueprint registered: %s", blueprint.name)


def _register_core_routes(app: Flask) -> None:
    """
    Register core built-in routes.

    Routes
    ------
    GET /               — Renders the home page (index.html).
    GET /favicon.ico    — Serves the application compass SVG icon.
    GET /api/health     — JSON liveness probe for monitoring.
    """
    favicon_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="#8B5CF6" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="10"/>'
        '<polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>'
        '</svg>'
    )

    @app.context_processor
    def inject_globals():
        """Make current_year available to every Jinja2 template automatically."""
        return {"current_year": datetime.now(timezone.utc).year}

    @app.route("/")
    def home():
        """Serve the application home page."""
        return render_template("index.html")

    @app.route("/favicon.ico")
    def favicon():
        """Serve inline SVG favicon so browser requests never 404."""
        resp = Response(favicon_svg, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/api/health")
    def health():
        """Liveness / readiness probe."""
        payload = {
            "status": "ok",
            "app":    "Smart College Indoor Navigation System",
            "env":    app.config.get("ENV", "unknown"),
            "time":   datetime.now(timezone.utc).isoformat(),
        }
        return jsonify(payload), 200


def _register_error_handlers(app: Flask) -> None:
    """
    Register error handlers returning structured JSON for `/api/*` requests
    and user-friendly HTML pages for browser routes without leaking tracebacks.
    """

    @app.errorhandler(404)
    def not_found(error):
        logger.warning("404 Not Found (%s): %s", request.path, error)
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "Endpoint or resource not found.",
                "code": "NOT_FOUND",
                "path": request.path,
            }), 404
        return render_template("errors/404.html", error=error), 404

    @app.errorhandler(405)
    def method_not_allowed(error):
        logger.warning("405 Method Not Allowed (%s %s): %s", request.method, request.path, error)
        if request.path.startswith("/api/"):
            return jsonify({
                "error": f"HTTP method '{request.method}' is not allowed for this endpoint.",
                "code": "METHOD_NOT_ALLOWED",
            }), 405
        return error

    @app.errorhandler(500)
    def internal_error(error):
        logger.error("500 Internal Server Error (%s): %s", request.path, error, exc_info=True)
        if request.path.startswith("/api/"):
            return jsonify({
                "error": "An unexpected internal server error occurred.",
                "code": "INTERNAL_SERVER_ERROR",
            }), 500
        return render_template("errors/500.html", error=error), 500

    @app.errorhandler(413)
    def file_too_large(error):
        """Triggered when a request payload exceeds MAX_CONTENT_LENGTH."""
        logger.warning("413 Payload Too Large: %s", error)
        return jsonify({
            "error":   "Payload too large",
            "message": f"Maximum request size is {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB.",
        }), 413


def _register_security_headers(app: Flask) -> None:
    """Attach standard security headers and prevent caching of admin responses."""
    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.path.startswith("/admin") or request.path.startswith("/api/admin"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response


if __name__ == "__main__":
    flask_app = create_app()
    flask_app.run(
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "5000")),
        debug=flask_app.config.get("DEBUG", False),
    )
