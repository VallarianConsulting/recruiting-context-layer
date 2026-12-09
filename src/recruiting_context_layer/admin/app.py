"""The admin web app: routes, auth gate and the "Run now" workers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, db, erase, matches, people, sync
from .config import Settings

HERE = Path(__file__).parent
DEFAULT_QUESTION = "Who fits this search, and what did they say about pay?"
ACTOR = "admin-screens"


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def create_app(settings: Settings | None = None, *, embedder: Any = None, llm: Any = None,
               lever_client: Callable[[], Any] | None = None) -> FastAPI:
    """``embedder`` / ``llm`` / ``lever_client`` replace the environment-built services (tests pass stubs)."""
    cfg = settings or Settings.from_env()
    app = FastAPI(title="Recruiting context layer admin", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    board = sync.RunBoard(inline=cfg.run_inline)
    limiter = auth.LoginLimiter()
    skipped: set[str] = set()
    state: dict[str, Any] = {"embedder": embedder}
    app.state.settings, app.state.board = cfg, board

    # ------------------------------------------------------------------------------------------ gate
    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        if not cfg.password:
            resp: Any = PlainTextResponse("The admin screens are closed: RCL_ADMIN_PASSWORD is not set.", status_code=503)
        elif path.startswith("/static/") or path == "/login" or auth.session_valid(cfg.secret, request.cookies.get(auth.COOKIE)):
            resp = await call_next(request)
        else:
            resp = _redirect("/login")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        return resp

    @app.exception_handler(psycopg.OperationalError)
    async def db_down(request: Request, exc: Exception):
        return PlainTextResponse("The database is not reachable. Check DATABASE_URL.", status_code=503)

    # ------------------------------------------------------------------------------------------ helpers
    def session(request: Request) -> str:
        return request.cookies.get(auth.COOKIE, "")

    def csrf(request: Request) -> str:
        return auth.csrf_token(cfg.secret, session(request))

    def check_csrf(request: Request, token: str) -> None:
        if not auth.csrf_ok(cfg.secret, session(request), token):
            raise PermissionError("bad form token")

    def page(request: Request, name: str, active: str, conn: Any, status: int = 200, **ctx: Any) -> HTMLResponse:
        ctx = {"active": active, "badge": f"{people.queued_count(conn):,}", "csrf": csrf(request), "request": request, **ctx}
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    def get_embedder() -> Any:
        if state["embedder"] is None:
            from ..pipeline.common import default_embedder

            state["embedder"] = default_embedder()
        return state["embedder"]

    @app.exception_handler(psycopg.errors.InvalidTextRepresentation)
    async def bad_id(request: Request, exc: Exception):
        return PlainTextResponse("Not found.", status_code=404)

    @app.exception_handler(PermissionError)
    async def forbidden(request: Request, exc: PermissionError):
        return PlainTextResponse("Form token missing or wrong. Reload the page and try again.", status_code=403)

    # ------------------------------------------------------------------------------------------ login
    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @app.post("/login")
    def login(request: Request, password: str = Form("")):
        who = request.client.host if request.client else "?"
        if limiter.blocked(who):
            return templates.TemplateResponse(request, "login.html", {"error": "Too many tries. Wait a minute."}, status_code=429)
        if not auth.password_ok(cfg.password, password):
            limiter.fail(who)
            return templates.TemplateResponse(request, "login.html", {"error": "Wrong password."}, status_code=401)
        limiter.clear(who)
        resp = _redirect("/sync")
        resp.set_cookie(auth.COOKIE, auth.make_session(cfg.secret, cfg.session_hours), httponly=True, samesite="strict",
                        secure=cfg.secure_cookie, max_age=cfg.session_hours * 3600, path="/")
        return resp

    @app.post("/logout")
    def logout(request: Request, token: str = Form("", alias="csrf")):
        check_csrf(request, token)
        resp = _redirect("/login")
        resp.delete_cookie(auth.COOKIE, path="/")
        return resp

    @app.get("/")
    def index():
        return _redirect("/sync")

    # ------------------------------------------------------------------------------------------ sync health
    @app.get("/sync", response_class=HTMLResponse)
    def sync_page(request: Request):
        with db.read(cfg.database_url) as conn:
            health = sync.sync_health(conn, cfg.stale_minutes)
            return page(request, "sync.html", "sync", conn, h=health, notices=board.notices())

    @app.get("/sync/failures/{key}", response_class=HTMLResponse)
    def failures(request: Request, key: str):
        if key not in sync.BY_KEY:
            return PlainTextResponse("No such source.", status_code=404)
        with db.read(cfg.database_url) as conn:
            return page(request, "failures.html", "sync", conn, label=sync.BY_KEY[key].label, items=sync.failures(conn, key))

    def _lever_work() -> str:
        from ..connectors.lever import LeverClient, from_env, reconcile, run_sync

        if lever_client is not None:
            client = lever_client()
        else:
            base, key = from_env()
            client = LeverClient.from_config(base, key)
        with db.write(cfg.database_url, dicts=False) as conn:
            res = run_sync(conn, client)
            counts = reconcile(conn, client)
            bad = [f"{t} {v['landed']} of {v['source']}" for t, v in counts.items() if not v["match"]]
            sync.save_check(conn, "lever", not bad, ", ".join(bad))
            conn.commit()
        return (f"Lever sync {res.status}: {res.opportunities} opportunities, {res.notes} notes, {res.dead_lettered} failed"
                + (f". {res.error}" if res.error else ""))

    def _transcripts_work() -> str:
        from ..connectors.transcripts import ingest_dir

        if not cfg.transcripts_dir:
            raise RuntimeError("TRANSCRIPTS_DIR is not set")
        res = ingest_dir(cfg.transcripts_dir, cfg.database_url)
        return f"Transcripts: {len(res.ingested)} new, {len(res.skipped)} unchanged, {len(res.dead_lettered)} failed, {len(res.removed)} removed"

    def _scores_work() -> str:
        from ..pipeline import run_downstream

        with db.write(cfg.database_url, dicts=False) as conn:
            result = run_downstream(conn, embedder=embedder, llm=llm, actor=ACTOR)
        done = ", ".join(f"{n} {r.processed}" for n, r in result.stages.items())
        return f"Pipeline ran ({done})" + (f". Errors: {'; '.join(result.errors)[:300]}" if result.errors else "")

    workers = {"lever": _lever_work, "transcripts": _transcripts_work, "scores": _scores_work}

    @app.post("/sync/run/{key}")
    def run_now(request: Request, key: str, token: str = Form("", alias="csrf")):
        check_csrf(request, token)
        if key not in sync.BY_KEY:
            return PlainTextResponse("No such source.", status_code=404)
        if key in workers:
            board.start(key, workers[key])
        else:
            board.state[key] = {"state": "failed", "message": "There is no connector for this source yet."}
        return _redirect("/sync")

    # ------------------------------------------------------------------------------------------ review queue
    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request, msg: str = ""):
        with db.read(cfg.database_url) as conn:
            item = people.next_review_item(conn, skipped)
            if item is None and skipped:
                skipped.clear()
                item = people.next_review_item(conn, skipped)
            return page(request, "review.html", "review", conn, item=item, left=people.queued_count(conn), msg=msg,
                        fmt=people.fmt_date)

    @app.post("/review/{review_id}")
    def review_decide(request: Request, review_id: str, decision: str = Form(""), token: str = Form("", alias="csrf")):
        check_csrf(request, token)
        if decision == "skip":
            skipped.add(review_id)
            return _redirect("/review")
        if decision not in ("same", "different"):
            return PlainTextResponse("Unknown decision.", status_code=400)
        try:
            with db.write(cfg.database_url) as conn:
                msg = people.decide_pair(conn, review_id, decision, actor=ACTOR)
        except people.AdminError as exc:
            msg = str(exc)
        return _redirect("/review?msg=" + quote(msg))

    # ------------------------------------------------------------------------------------------ search and match
    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, search: str = "", q: str | None = None):
        with db.read(cfg.database_url) as conn:
            opens = matches.open_searches(conn)
            chosen = search or (opens[0]["id"] if opens else "")
            header = matches.search_header(conn, chosen) if chosen else None
            if header is None and chosen:
                return page(request, "search.html", "search", conn, status=404, header=None, opens=opens, cands=[], asked=None,
                            question=DEFAULT_QUESTION, error="That search does not exist.")
            asked = matches.ask(conn, get_embedder(), q) if q is not None and q.strip() else None
            cands = [] if asked is not None or header is None else matches.ranked_candidates(conn, chosen)
            return page(request, "search.html", "search", conn, header=header, opens=opens, cands=cands, asked=asked,
                        question=q if q is not None and q.strip() else DEFAULT_QUESTION, error=None, chosen=chosen)

    # ------------------------------------------------------------------------------------------ people
    @app.get("/people", response_class=HTMLResponse)
    def people_page(request: Request, q: str = ""):
        with db.read(cfg.database_url) as conn:
            found = people.search_people(conn, q) if q.strip() else None
            return page(request, "people.html", "people", conn, q=q, found=found)

    @app.get("/people/{person_id}", response_class=HTMLResponse)
    def person_page(request: Request, person_id: str, msg: str = ""):
        try:
            with db.read(cfg.database_url) as conn:
                p = people.person_detail(conn, person_id)
                if p is None:
                    return page(request, "people.html", "people", conn, status=404, q="", found=[], msg="No such person.")
                return page(request, "person.html", "people", conn, p=p, msg=msg, fmt=people.fmt_date)
        except psycopg.errors.InvalidTextRepresentation:
            return PlainTextResponse("No such person.", status_code=404)

    @app.post("/people/merges/{audit_id}/undo")
    def undo(request: Request, audit_id: int, token: str = Form("", alias="csrf")):
        check_csrf(request, token)
        target = "/people"
        try:
            with db.write(cfg.database_url) as conn:
                res = people.undo_merge(conn, audit_id, actor=ACTOR)
            target = f"/people/{res['survivor']}?msg=" + quote("Merge undone. The two people are separate again.")
        except people.AdminError as exc:
            row = None
            with db.read(cfg.database_url) as conn:
                row = db.q1(conn, "select entity_id from audit_log where id = %s", (audit_id,))
            target = (f"/people/{row['entity_id']}" if row else "/people") + "?msg=" + quote(str(exc))
        return _redirect(target)

    # ------------------------------------------------------------------------------------------ privacy requests
    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request, q: str = ""):
        with db.read(cfg.database_url) as conn:
            found = people.search_people(conn, q) if q.strip() else None
            receipts = db.q(conn, "select id, at, after->'retired_id_codes' as codes, after->'rows_removed' as removed from audit_log "
                                  "where action = %s order by id desc limit 20", (erase.RECEIPT_ACTION,))
            return page(request, "privacy.html", "privacy", conn, q=q, found=found, receipts=receipts)

    @app.get("/privacy/{person_id}", response_class=HTMLResponse)
    def privacy_confirm(request: Request, person_id: str):
        try:
            with db.read(cfg.database_url) as conn:
                scope = erase.build_scope(conn, person_id)
                counts = {k: v for k, v in erase.footprint(conn, scope).items() if v}
                unlinked = erase.unlinked_matches(conn, scope.emails)
                return page(request, "privacy_confirm.html", "privacy", conn, scope=scope, counts=counts, person_id=person_id,
                            unlinked=unlinked)
        except (people.AdminError, psycopg.errors.InvalidTextRepresentation):
            return PlainTextResponse("No such person.", status_code=404)

    @app.post("/privacy/{person_id}/delete", response_class=HTMLResponse)
    async def privacy_delete(request: Request, person_id: str):
        form = await request.form()
        confirm, token = str(form.get("confirm", "")), str(form.get("csrf", ""))
        check_csrf(request, token)
        extra = []
        for v in form.getlist("also"):
            src, _, rid = str(v).partition("|")
            extra.append((src, rid))
        try:
            with db.write(cfg.database_url) as conn:
                scope = erase.build_scope(conn, person_id, extra)
                if confirm.strip().upper() != scope.id_codes[0] and confirm.strip().upper() not in scope.id_codes:
                    return PlainTextResponse(f"Nothing was deleted: type the person's ID ({', '.join(scope.id_codes)}) to confirm.", status_code=400)
                res = erase.delete_everywhere(conn, person_id, actor=ACTOR, extra_keys=extra)
        except (people.AdminError, psycopg.errors.InvalidTextRepresentation) as exc:
            return PlainTextResponse(f"Nothing was deleted. {exc}", status_code=400)
        with db.read(cfg.database_url) as conn:
            return page(request, "proof.html", "privacy", conn, res=res)

    return app
