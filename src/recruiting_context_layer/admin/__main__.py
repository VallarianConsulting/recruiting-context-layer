"""``rcl-admin`` or ``python -m recruiting_context_layer.admin``: serve the admin screens."""

from __future__ import annotations

import argparse
import os
import sys

from .app import create_app
from .config import Settings


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rcl-admin", description="Serve the recruiting context layer admin screens")
    p.add_argument("--host", default=os.environ.get("RCL_ADMIN_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("RCL_ADMIN_PORT", "8800")))
    a = p.parse_args(argv)
    cfg = Settings.from_env()
    missing = [n for n, v in (("DATABASE_URL", cfg.database_url), ("RCL_ADMIN_PASSWORD", cfg.password)) if not v]
    if missing:
        print(f"error: set {' and '.join(missing)} before starting the admin screens", file=sys.stderr)
        return 2
    import uvicorn

    uvicorn.run(create_app(cfg), host=a.host, port=a.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
