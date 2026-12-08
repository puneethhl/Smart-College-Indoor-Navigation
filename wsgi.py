"""
wsgi.py — Production WSGI Entry Point
=====================================
Exposes the `app` WSGI callable for Gunicorn / Render deployments:

    gunicorn wsgi:app
    # or equivalently:
    gunicorn "app:create_app()"
"""

from app import create_app

app = create_app()
