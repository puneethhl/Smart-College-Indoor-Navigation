"""
routes/__init__.py — Application Route Blueprints Package
=========================================================
"""

from routes.admin_routes import admin_bp
from routes.floor_routes import floor_bp
from routes.navigation_routes import navigation_bp

__all__ = [
    "admin_bp",
    "floor_bp",
    "navigation_bp",
]
