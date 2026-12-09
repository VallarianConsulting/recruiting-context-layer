"""The admin screens are closed without a password, and open only with the right one (live-DB-free where possible)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from recruiting_context_layer.admin import Settings, auth, create_app  # noqa: E402

ROUTES = ["/", "/sync", "/review", "/search", "/people", "/people/x", "/privacy", "/login", "/sync/failures/lever"]


def client(password: str = "pw-one", **kw) -> TestClient:
    cfg = Settings(database_url="postgresql://nobody@127.0.0.1:1/none", password=password, secret=b"k" * 32, **kw)
    return TestClient(create_app(cfg), base_url="http://admin.test", follow_redirects=False)


@pytest.mark.parametrize("path", ROUTES)
def test_without_a_configured_password_every_screen_refuses(path):
    r = client(password="").get(path)
    assert r.status_code == 503 and "RCL_ADMIN_PASSWORD" in r.text


def test_without_a_configured_password_login_cannot_succeed():
    c = client(password="")
    assert c.post("/login", data={"password": ""}).status_code == 503
    assert auth.COOKIE not in c.cookies


@pytest.mark.parametrize("path", [p for p in ROUTES if p != "/login"])
def test_without_a_session_every_screen_redirects_to_login(path):
    r = client().get(path)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_posts_without_a_session_are_refused_too():
    c = client()
    for path in ("/sync/run/lever", "/review/x", "/people/merges/1/undo", "/privacy/x/delete", "/logout"):
        assert c.post(path, data={}).status_code == 303


def test_wrong_password_is_refused_and_right_password_sets_an_httponly_strict_cookie():
    c = client()
    bad = c.post("/login", data={"password": "nope"})
    assert bad.status_code == 401 and auth.COOKIE not in bad.headers.get("set-cookie", "")
    ok = c.post("/login", data={"password": "pw-one"})
    assert ok.status_code == 303 and ok.headers["location"] == "/sync"
    cookie = ok.headers["set-cookie"].lower()
    assert auth.COOKIE in cookie and "httponly" in cookie and "samesite=strict" in cookie


def test_secure_flag_follows_the_setting():
    c = client(secure_cookie=True)
    assert "secure" in c.post("/login", data={"password": "pw-one"}).headers["set-cookie"].lower()


def test_forged_tampered_and_expired_cookies_are_refused():
    secret = b"k" * 32
    good = auth.make_session(secret, 12)
    assert auth.session_valid(secret, good)
    assert not auth.session_valid(secret, good[:-1] + ("0" if good[-1] != "0" else "1"))
    assert not auth.session_valid(b"other-secret", good)
    assert not auth.session_valid(secret, auth.make_session(secret, 12, now=0))     # expired long ago
    assert not auth.session_valid(secret, "1.2.3") and not auth.session_valid(secret, "") and not auth.session_valid(secret, None)
    c = client()
    c.cookies.set(auth.COOKIE, "9999999999.abc.deadbeef")
    assert c.get("/sync").status_code == 303


def test_wrong_passwords_get_throttled_after_five():
    c = client()
    codes = [c.post("/login", data={"password": "no"}).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5 and codes[5:] == [429, 429]
    assert c.post("/login", data={"password": "pw-one"}).status_code == 429     # even the right one waits


def test_posts_need_the_form_token():
    c = client()
    c.post("/login", data={"password": "pw-one"})
    assert c.post("/sync/run/lever", data={}).status_code == 403
    assert c.post("/sync/run/lever", data={"csrf": "wrong"}).status_code == 403
    assert c.post("/logout", data={"csrf": "wrong"}).status_code == 403


def test_logout_drops_the_session():
    c = client()
    c.post("/login", data={"password": "pw-one"})
    t = auth.csrf_token(b"k" * 32, c.cookies.get(auth.COOKIE))
    r = c.post("/logout", data={"csrf": t})
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_password_compare_and_token_helpers():
    assert auth.password_ok("a", "a") and not auth.password_ok("a", "b") and not auth.password_ok("", "") and not auth.password_ok("", "x")
    assert auth.csrf_ok(b"s", "sess", auth.csrf_token(b"s", "sess"))
    assert not auth.csrf_ok(b"s", "sess", auth.csrf_token(b"s", "other")) and not auth.csrf_ok(b"s", None, "x")


def test_headers_forbid_caching_and_framing():
    r = client().get("/login")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
