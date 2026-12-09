"""CLI: python -m recruiting_context_layer.lever_compat --data <file> --port <n>"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .ratelimit import DEFAULT_BURST, DEFAULT_RATE
from .store import FixtureError, Store
from .webhooks import Webhooks


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="lever_compat", description="Lever-API-compatible local server")
    p.add_argument("--data", default=os.environ.get("LEVER_COMPAT_DATA"), help="JSON data file (env LEVER_COMPAT_DATA)")
    p.add_argument("--port", type=int, default=int(os.environ.get("LEVER_COMPAT_PORT", "8765")))
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--api-key", action="append", default=[], help="accepted API key (repeatable; env LEVER_COMPAT_API_KEYS, comma separated)")
    p.add_argument("--webhooks", help="JSON file: [{\"url\", \"event\", \"signatureToken\", \"conditions\"?}]")
    p.add_argument("--rate", type=float, default=DEFAULT_RATE, help="steady requests/second per key")
    p.add_argument("--burst", type=int, default=DEFAULT_BURST, help="burst size per key")
    a = p.parse_args(argv)

    keys = a.api_key + [k for k in os.environ.get("LEVER_COMPAT_API_KEYS", "").split(",") if k]
    if not a.data:
        p.error("--data (or LEVER_COMPAT_DATA) is required")
    if not keys:
        p.error("at least one --api-key (or LEVER_COMPAT_API_KEYS) is required")

    import uvicorn

    from .app import create_app

    hooks = Webhooks()
    try:
        store = Store.from_file(a.data, lambda: int(time.time() * 1000), hooks)
        if a.webhooks:
            for h in json.loads(open(a.webhooks).read()):
                hooks.register(h["url"], h["event"], h.get("conditions"), h.get("signatureToken"))
    except (FixtureError, OSError, KeyError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(store, keys, rate=a.rate, burst=a.burst), host=a.host, port=a.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
