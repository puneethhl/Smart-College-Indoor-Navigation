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
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent
_EPHEMERAL_DEV_SECRET = secrets.token_hex(32)


def normalize_database_url(raw_url: str | None) -> str:
    """
    Normalize a PostgreSQL connection URL (e.g. from Neon or Render):
    - Trims whitespace and returns '' when unset.
    - Converts legacy `postgres://` scheme to `postgresql://`.
    - Enforces `sslmode=require` for remote cloud PostgreSQL hosts (such as `*.neon.tech`)
      when no explicit `sslmode` parameter is present.
    """
    if not raw_url:
        return ""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://"):]
    if not cleaned.startswith("postgresql://"):
        return cleaned

    parts = urlsplit(cleaned)
    hostname = (parts.hostname or "").lower()
    is_local = hostname in ("", "localhost", "127.0.0.1", "::1")
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    has_sslmode = any(k.lower() == "sslmode" for k, _ in query_pairs)
    if not is_local and not has_sslmode:
        query_pairs.append(("sslmode", "require"))
        cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), parts.fragment))
    return cleaned


def redact_database_url(raw_url: str | None) -> str:
    """Return a log-safe representation of a database URL with any password masked."""
    if not raw_url:
        return ""
    try:
        parts = urlsplit(raw_url.strip())
        if parts.password:
            user = parts.username or ""
            host = parts.hostname or ""
            port_part = f":{parts.port}" if parts.port else ""
            netloc = f"{user}:***@{host}{port_part}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "<redacted-db-url>"
    return raw_url


def resolve_database_path() -> Path:
    """
    Resolve the local SQLite database file path.
    Uses `COLLEGE_NAV_DATABASE_PATH` when set, defaulting to `<project_root>/database/campus.db`.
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

    DATABASE_URL: str   = normalize_database_url(os.getenv("DATABASE_URL"))
    DB_BACKEND: str     = "postgres" if DATABASE_URL else "sqlite"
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
    Local development settings (SQLite by default unless DATABASE_URL is explicitly exported).
    """

    DEBUG: bool   = True
    TESTING: bool = False
    ENV: str      = "development"

    SESSION_COOKIE_SECURE: bool   = False
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str  = "Lax"


class ProductionConfig(BaseConfig):
    """
    Hardened production settings (Neon PostgreSQL via DATABASE_URL on Render).
    """

    DEBUG: bool   = False
    TESTING: bool = False
    ENV: str      = "production"

    SECRET_KEY: str = os.getenv("COLLEGE_NAV_SECRET_KEY", "").strip()

    @classmethod
    def validate(cls) -> None:
        """
        Raise RuntimeError if required production secrets/database variables are missing.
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

        env_db_url = normalize_database_url(os.getenv("DATABASE_URL"))
        env_sqlite_path = os.getenv("COLLEGE_NAV_DATABASE_PATH", "").strip()
        cls.DATABASE_URL = env_db_url
        cls.DB_BACKEND = "postgres" if env_db_url else "sqlite"
        if not env_db_url and not env_sqlite_path:
            raise RuntimeError(
                "\n\n[FATAL] ProductionConfig requires DATABASE_URL (Neon PostgreSQL) "
                "to be set in the environment.\n"
            )

    SESSION_COOKIE_SECURE: bool   = True
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str  = "Lax"


config_map: dict = {
    "development": DevelopmentConfig,
    "production":  ProductionConfig,
    "default":     DevelopmentConfig,
}
