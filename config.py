"""
config.py — Application Configuration
======================================
Defines three configuration classes:

    BaseConfig          Shared defaults for every environment.
    DevelopmentConfig   Local development overrides (DEBUG on, relaxed cookies).
    ProductionConfig    Hardened production settings (no DEBUG, secure cookies).

Usage in app.py
---------------
    from config import DevelopmentConfig, ProductionConfig
    import os

    env = os.getenv("FLASK_ENV", "development")
    app.config.from_object(ProductionConfig if env == "production" else DevelopmentConfig)

Environment variables required in production
--------------------------------------------
    COLLEGE_NAV_SECRET_KEY   — Random, unguessable string (minimum 32 characters).
                               Generate one with:
                                   python -c "import secrets; print(secrets.token_hex(32))"
                               Store in a .env file (dev) or the host's secret manager (prod).
                               Never commit this value to version control.
"""

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
_EPHEMERAL_DEV_SECRET = secrets.token_hex(32)


def resolve_database_path() -> Path:
    """
    Resolve the SQLite database file path.
    Uses `COLLEGE_NAV_DATABASE_PATH` when set (e.g. `/var/data/campus.db` on Render),
    defaulting to `<project_root>/database/campus.db` for local development.
    """
    env_db = os.getenv("COLLEGE_NAV_DATABASE_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    return BASE_DIR / "database" / "campus.db"


class BaseConfig:
    """
    Settings that are identical across development and production.
    Environment-specific classes inherit from this and override only what
    they need to change.
    """

    SECRET_KEY: str = os.getenv("COLLEGE_NAV_SECRET_KEY", "").strip() or _EPHEMERAL_DEV_SECRET

    DATABASE_PATH: Path = resolve_database_path()
    DATABASE_DIR: Path  = DATABASE_PATH.parent

    STATIC_FOLDER: Path  = BASE_DIR / "static"
    MAPS_FOLDER: Path    = STATIC_FOLDER / "maps"

    MAX_CONTENT_LENGTH: int = 8 * 1024 * 1024

    TEMPLATES_FOLDER: Path = BASE_DIR / "templates"

    WTF_CSRF_ENABLED: bool = True

    SESSION_COOKIE_NAME: str        = "college_nav_session"
    PERMANENT_SESSION_LIFETIME: int = 3600


class DevelopmentConfig(BaseConfig):
    """
    Local development settings.

    * DEBUG=True enables the interactive Werkzeug debugger and auto-reloader.
    * TESTING=False keeps error handling in its normal (non-test) mode.
    * Cookie security flags are relaxed so the app works over plain HTTP
      on localhost without browser warnings.
    """

    DEBUG: bool   = True
    TESTING: bool = False
    ENV: str      = "development"

    SESSION_COOKIE_SECURE: bool   = False
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str  = "Lax"


class ProductionConfig(BaseConfig):
    """
    Hardened production settings.

    * DEBUG and TESTING are always False — no stack traces exposed to users.
    * SECRET_KEY MUST be provided via the COLLEGE_NAV_SECRET_KEY environment
      variable (minimum 32 characters); startup raises RuntimeError if unset.
    * All session cookie security flags are enabled.
    """

    DEBUG: bool   = False
    TESTING: bool = False
    ENV: str      = "production"

    SECRET_KEY: str = os.getenv("COLLEGE_NAV_SECRET_KEY", "").strip()

    @classmethod
    def validate(cls) -> None:
        """
        Raise RuntimeError if COLLEGE_NAV_SECRET_KEY has not been properly set.
        Call this once at application startup, before serving any requests.
        """
        env_key = os.getenv("COLLEGE_NAV_SECRET_KEY", "").strip()
        cls.SECRET_KEY = env_key
        if not env_key or len(env_key) < 32:
            raise RuntimeError(
                "\n\n[FATAL] ProductionConfig requires the environment variable "
                "COLLEGE_NAV_SECRET_KEY to be set to a secure random value (>= 32 chars).\n"
                "Generate one with:\n"
                "    python -c \"import secrets; print(secrets.token_hex(32))\"\n"
            )

    SESSION_COOKIE_SECURE: bool   = True
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str  = "Lax"


config_map: dict = {
    "development": DevelopmentConfig,
    "production":  ProductionConfig,
    "default":     DevelopmentConfig,
}
