"""The admin screens: sync health, the review queue, search and match, people, privacy requests.

A small FastAPI + Jinja2 app over the same database the pipeline writes. Reads run as the ``recruiter`` database
role and writes as ``admin``; a single password from ``RCL_ADMIN_PASSWORD`` guards every screen. See docs/admin.md.
"""

from .app import create_app
from .config import Settings

__all__ = ["Settings", "create_app"]
