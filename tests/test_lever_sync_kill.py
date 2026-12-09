"""Kill -9 a real sync process mid-backfill, re-run, and compare with a clean run."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

pytest.importorskip("uvicorn")
import httpx  # noqa: E402

from tests.lever_sync_helpers import FIXTURE, KEY, create_scratch_db, drop_scratch_db, snapshot  # noqa: E402

SRC = str(Path(__file__).parents[1] / "src")
SLOW_CHILD = (
    "import os, time, psycopg\n"
    "from recruiting_context_layer.connectors.lever import LeverClient, from_env, run_sync\n"
    "base, key = from_env()\n"
    "run_sync(psycopg.connect(os.environ['DATABASE_URL']), LeverClient.from_config(base, key), page_size=5,\n"
    "         on_page=lambda n: time.sleep(1.5))\n"
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server():
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "recruiting_context_layer.lever_compat", "--data", str(FIXTURE),
                             "--port", str(port), "--api-key", KEY], env={**os.environ, "PYTHONPATH": SRC})
    base = f"http://127.0.0.1:{port}/v1"
    for _ in range(100):
        try:
            if httpx.get(base + "/stages", auth=(KEY, "")).status_code == 200:
                break
        except httpx.TransportError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield base
    proc.terminate()
    proc.wait(10)


def test_sigkill_mid_backfill_then_rerun_equals_a_clean_run(database_url, server):
    killed_name, killed_dsn = create_scratch_db(database_url, "killed")
    clean_name, clean_dsn = create_scratch_db(database_url, "clean")
    try:
        env = {**os.environ, "PYTHONPATH": SRC, "LEVER_BASE_URL": server, "LEVER_API_KEY": KEY, "DATABASE_URL": killed_dsn}
        child = subprocess.Popen([sys.executable, "-c", SLOW_CHILD], env=env)
        landed = 0
        with psycopg.connect(killed_dsn, autocommit=True) as c:
            for _ in range(200):
                landed = c.execute("select count(*) from raw_records where record_type='opportunity'").fetchone()[0]
                if landed >= 10 or child.poll() is not None:
                    break
                time.sleep(0.1)
            child.send_signal(signal.SIGKILL)
            child.wait(10)
            assert child.returncode == -signal.SIGKILL
            landed = c.execute("select count(*) from raw_records where record_type='opportunity'").fetchone()[0]
            assert 10 <= landed < 25, f"kill did not land mid-backfill ({landed} landed)"
            assert c.execute("select cursor is not null and watermark is null from sync_state").fetchone()[0]

        for dsn in (killed_dsn, clean_dsn):
            r = subprocess.run([sys.executable, "-m", "recruiting_context_layer.connectors.lever", "--page-size", "5", "--reconcile"],
                               env={**env, "DATABASE_URL": dsn}, capture_output=True, text=True, timeout=120)
            assert r.returncode == 0, r.stderr
            assert "'match': False" not in r.stdout
        after_kill, clean = snapshot(killed_dsn), snapshot(clean_dsn)
        assert after_kill == clean and after_kill["dupes"] == []
        assert len(clean["raw"]) > 25
    finally:
        drop_scratch_db(database_url, killed_name)
        drop_scratch_db(database_url, clean_name)
