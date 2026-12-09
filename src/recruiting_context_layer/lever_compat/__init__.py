"""A Lever-API-compatible local server.

Serves the subset of Lever's public REST API (https://hire.lever.co/developer/documentation)
that the connectors read, from an in-memory store loaded from a JSON file. Pointing a client
at Lever's real sandbox instead is a change of base URL and API key only.
"""

from .app import create_app
from .store import FixtureError, Store
from .webhooks import verify_signature

__all__ = ["create_app", "Store", "FixtureError", "verify_signature"]
