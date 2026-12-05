"""Cloudflare Workers entry point (Python Workers + Flask)."""
from workers import wsgi

from app import app

Default = wsgi.entrypoint(app)
