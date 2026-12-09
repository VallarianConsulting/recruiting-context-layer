"""Starts the real server process via the documented CLI and talks to it over HTTP."""

import base64
import http.server
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("uvicorn")
import httpx  # noqa: E402

from recruiting_context_layer.lever_compat import verify_signature  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "lever_compat" / "lever_compat_small.json"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_cli_serves_and_delivers_signed_webhook(tmp_path):
    received = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    recv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=recv.serve_forever, daemon=True).start()
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps([{"url": f"http://127.0.0.1:{recv.server_port}/", "event": "candidateDeleted",
                                  "signatureToken": "cli-secret"}]))
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "recruiting_context_layer.lever_compat", "--data", str(FIXTURE),
                             "--port", str(port), "--api-key", "cli-key", "--webhooks", str(hooks)],
                            stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    auth = ("cli-key", "")
    try:
        for _ in range(100):
            try:
                if httpx.get(base + "/v1/stages", auth=auth).status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")
        assert httpx.get(base + "/v1/stages", auth=("wrong", "")).status_code == 401
        oid = httpx.get(base + "/v1/opportunities", auth=auth, params={"limit": 1}).json()["data"][0]["id"]
        assert httpx.delete(f"{base}/_local/opportunities/{oid}", auth=auth).status_code == 204
        for _ in range(50):
            if received:
                break
            time.sleep(0.1)
        assert received and received[0]["event"] == "candidateDeleted"
        assert verify_signature("cli-secret", received[0])
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        recv.shutdown()


def test_cli_refuses_missing_key_and_missing_file():
    r = subprocess.run([sys.executable, "-m", "recruiting_context_layer.lever_compat", "--data", str(FIXTURE)],
                       capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin", "PYTHONPATH": ":".join(sys.path)})
    assert r.returncode == 2 and "api-key" in r.stderr
    r = subprocess.run([sys.executable, "-m", "recruiting_context_layer.lever_compat", "--data", "/nonexistent.json",
                        "--api-key", "k"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "not found" in r.stderr
