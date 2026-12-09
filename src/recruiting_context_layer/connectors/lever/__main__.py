"""python -m recruiting_context_layer.connectors.lever  (env: LEVER_BASE_URL, LEVER_API_KEY, DATABASE_URL)."""

from __future__ import annotations

import argparse
import os
import sys

import psycopg

from .client import LeverClient, LeverError
from .config import from_env
from .sync import reconcile, run_sync


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rcl-lever-sync")
    p.add_argument("--page-size", type=int, default=100)
    p.add_argument("--reconcile", action="store_true", help="compare source and landed counts after the run")
    a = p.parse_args(argv)
    dsn = os.environ.get("DATABASE_URL", "")
    try:
        if not dsn:
            raise ValueError("missing environment variable: DATABASE_URL")
        base, key = from_env()
        client = LeverClient.from_config(base, key)
        with psycopg.connect(dsn) as conn:
            res = run_sync(conn, client, page_size=a.page_size)
            print(res)
            if a.reconcile:
                print(reconcile(conn, client))
            return 0 if res.status == "ok" else 3
    except (ValueError, LeverError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
