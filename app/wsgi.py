"""
WSGI entry point for Gunicorn.

Usage:
    gunicorn app.wsgi:app --bind 0.0.0.0:8000

This module is imported as ``app.wsgi`` so the application factory
is resolved through the package's __init__.
"""

from app.app import create_app

app = create_app()
