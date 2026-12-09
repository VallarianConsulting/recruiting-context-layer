"""FastAPI application implementing the Lever REST API subset under /v1."""

from __future__ import annotations

import base64
import binascii
import hmac
import time
from collections.abc import Callable, Iterable

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from .ratelimit import DEFAULT_BURST, DEFAULT_RATE, TokenBuckets
from .store import BadRequest, NotFound, Store
from .webhooks import EVENTS, Webhooks


class LeverError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


def _int(request: Request, name: str) -> int | None:
    raw = request.query_params.get(name)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        raise LeverError(400, "BadRequest", f"{name} must be an integer timestamp in milliseconds") from None


def _bool(request: Request, name: str) -> bool | None:
    raw = request.query_params.get(name)
    if raw is None:
        return None
    if raw not in ("true", "false"):
        raise LeverError(400, "BadRequest", f"{name} must be true or false")
    return raw == "true"


def _page(request: Request) -> tuple[int, str | None]:
    raw = request.query_params.get("limit")
    limit = 100
    if raw is not None:
        try:
            limit = int(raw)
        except ValueError:
            raise LeverError(400, "BadRequest", "limit must be an integer between 1 and 100") from None
        if not 1 <= limit <= 100:
            raise LeverError(400, "BadRequest", "limit must be an integer between 1 and 100")
    return limit, request.query_params.get("offset")


def _expand(request: Request) -> set[str]:
    vals = set()
    for raw in request.query_params.getlist("expand"):
        vals.update(v.strip() for v in raw.split(",") if v.strip())
    bad = vals - {"stage", "contact", "applications", "owner", "followers", "sourcedBy"}
    if bad:
        raise LeverError(400, "BadRequest", f"unsupported expand value(s): {', '.join(sorted(bad))}")
    return vals


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise LeverError(400, "BadRequest", "request body must be valid JSON") from None
    if not isinstance(body, dict):
        raise LeverError(400, "BadRequest", "request body must be a JSON object")
    return body


def _opp_filter(request: Request) -> Callable[[dict], bool]:
    q = request.query_params
    ts = {n: _int(request, n) for n in ("created_at_start", "created_at_end", "updated_at_start",
                                         "updated_at_end", "advanced_at_start", "advanced_at_end",
                                         "archived_at_start", "archived_at_end")}
    archived = _bool(request, "archived")
    conf = q.get("confidentiality", "non-confidential")
    if conf not in ("confidential", "non-confidential", "all"):
        raise LeverError(400, "BadRequest", "confidentiality must be confidential, non-confidential or all")
    stage_ids, tags = set(q.getlist("stage_id")), set(q.getlist("tag"))
    origins, contact_ids = set(q.getlist("origin")), set(q.getlist("contact_id"))
    reasons, emails = set(q.getlist("archive_reason_id")), set(q.getlist("email"))

    def in_range(v, lo, hi):
        if lo is None and hi is None:
            return True
        if v is None:
            return False
        return (lo is None or v >= lo) and (hi is None or v <= hi)

    def flt(o: dict) -> bool:
        arch = o.get("archived") or {}
        is_arch = arch.get("archivedAt") is not None
        if conf != "all" and (o.get("confidentiality", "non-confidential") != conf):
            return False
        if archived is not None and is_arch != archived:
            return False
        if stage_ids and o["stage"] not in stage_ids:
            return False
        if tags and not tags & set(o.get("tags", [])):
            return False
        if origins and o.get("origin") not in origins:
            return False
        if contact_ids and o["contact"] not in contact_ids:
            return False
        if reasons and arch.get("reason") not in reasons:
            return False
        if emails and not emails & set(o.get("emails", [])):
            return False
        return (in_range(o["createdAt"], ts["created_at_start"], ts["created_at_end"])
                and in_range(o["updatedAt"], ts["updated_at_start"], ts["updated_at_end"])
                and in_range(o.get("lastAdvancedAt"), ts["advanced_at_start"], ts["advanced_at_end"])
                and in_range(arch.get("archivedAt"), ts["archived_at_start"], ts["archived_at_end"]))
    return flt


def create_app(store: Store, api_keys: Iterable[str], *, rate: float = DEFAULT_RATE,
               burst: int = DEFAULT_BURST, clock: Callable[[], float] = time.time) -> FastAPI:
    keys = {k for k in api_keys if k}
    if not keys:
        raise ValueError("at least one API key is required")
    buckets = TokenBuckets(clock, rate, burst)
    app = FastAPI(title="Lever-API-compatible local server", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.webhooks = store, store.webhooks

    @app.exception_handler(LeverError)
    async def _lever_error(_: Request, exc: LeverError):
        return JSONResponse({"code": exc.code, "message": exc.message}, exc.status, headers=exc.headers)

    @app.exception_handler(NotFound)
    async def _nf(_: Request, exc: NotFound):
        return JSONResponse({"code": "ResourceNotFound", "message": str(exc)}, 404)

    @app.exception_handler(BadRequest)
    async def _br(_: Request, exc: BadRequest):
        return JSONResponse({"code": "BadRequest", "message": str(exc)}, 400)

    @app.exception_handler(404)
    async def _unknown(_: Request, __):
        return JSONResponse({"code": "ResourceNotFound", "message": "unknown method or path"}, 404)

    def guard(request: Request) -> str:
        unauth = LeverError(401, "Unauthorized", "A valid API key was not provided",
                            {"WWW-Authenticate": 'Basic realm="Lever"'})
        header = request.headers.get("authorization", "")
        scheme, _, cred = header.partition(" ")
        if scheme.lower() != "basic":
            raise unauth
        try:
            user = base64.b64decode(cred, validate=True).decode().partition(":")[0]
        except (binascii.Error, UnicodeDecodeError):
            raise unauth from None
        if not any(hmac.compare_digest(user, k) for k in keys):
            raise unauth
        ok, retry = buckets.take(user)
        if not ok:
            raise LeverError(429, "TooManyRequests", "Rate limit exceeded; retry with backoff",
                             {"Retry-After": str(retry)})
        return user

    api = Depends(guard)

    # --- opportunities -------------------------------------------------------------------
    @app.get("/v1/opportunities", dependencies=[api])
    def list_opps(request: Request):
        flt, expand = _opp_filter(request), _expand(request)
        limit, offset = _page(request)
        return store.list_opportunities(flt, expand, limit, offset)

    @app.get("/v1/opportunities/deleted", dependencies=[api])
    def list_deleted(request: Request):
        limit, offset = _page(request)
        return store.list_deleted(_int(request, "deleted_at_start"), _int(request, "deleted_at_end"),
                                  limit, offset)

    @app.get("/v1/opportunities/{opp_id}", dependencies=[api])
    def get_opp(opp_id: str, request: Request):
        return {"data": store.get_opportunity(opp_id, _expand(request))}

    @app.put("/v1/opportunities/{opp_id}/stage", dependencies=[api])
    async def put_stage(opp_id: str, request: Request):
        body = await _json(request)
        if not isinstance(body.get("stage"), str):
            raise LeverError(400, "BadRequest", "stage (a stage id) is required")
        return {"data": store.change_stage(opp_id, body["stage"])}

    @app.put("/v1/opportunities/{opp_id}/archived", dependencies=[api])
    async def put_archived(opp_id: str, request: Request):
        body = await _json(request)
        if "reason" not in body or not (body["reason"] is None or isinstance(body["reason"], str)):
            raise LeverError(400, "BadRequest", "reason (an archive reason id, or null to unarchive) is required")
        return {"data": store.set_archived(opp_id, body["reason"])}

    # --- notes -----------------------------------------------------------------------------
    @app.get("/v1/opportunities/{opp_id}/notes", dependencies=[api])
    def list_notes(opp_id: str, request: Request):
        limit, offset = _page(request)
        return store.list_notes(opp_id, limit, offset)

    @app.get("/v1/opportunities/{opp_id}/notes/{note_id}", dependencies=[api])
    def get_note(opp_id: str, note_id: str):
        return {"data": store.get_note(opp_id, note_id)}

    @app.post("/v1/opportunities/{opp_id}/notes", status_code=201, dependencies=[api])
    async def post_note(opp_id: str, request: Request):
        body = await _json(request)
        value = body.get("value")
        if not isinstance(value, str) or not value:
            raise LeverError(400, "BadRequest", "value (the note text) is required")
        score = body.get("score")
        if score is not None and (isinstance(score, bool) or score not in (1, 2, 3, 4)):
            raise LeverError(400, "BadRequest", "score must be an integer from 1 to 4")
        secret = body.get("secret", False)
        if not isinstance(secret, bool):
            raise LeverError(400, "BadRequest", "secret must be a boolean")
        created = body.get("createdAt")
        if created is not None and (isinstance(created, bool) or not isinstance(created, int)):
            raise LeverError(400, "BadRequest", "createdAt must be a millisecond timestamp")
        return {"data": {"noteId": store.add_note(opp_id, value, secret, score, created,
                                                   request.query_params.get("perform_as"))}}

    # --- contacts, stages, archive reasons ------------------------------------------------
    @app.get("/v1/contacts/{contact_id}", dependencies=[api])
    def get_contact(contact_id: str):
        return {"data": store.get_contact(contact_id)}

    @app.get("/v1/stages", dependencies=[api])
    def list_stages(request: Request):
        return store.list_stages(*_page(request))

    @app.get("/v1/stages/{stage_id}", dependencies=[api])
    def get_stage(stage_id: str):
        return {"data": store.get_stage(stage_id)}

    @app.get("/v1/archive_reasons", dependencies=[api])
    def list_reasons(request: Request):
        return store.list_archive_reasons(*_page(request))

    # --- webhooks (Lever: "Webhooks via the API") ------------------------------------------
    def _check_hook(body: dict) -> tuple[str, str, dict]:
        url, event = body.get("url"), body.get("event")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise LeverError(400, "BadRequest", "url is required and must be an http(s) URL")
        if event not in EVENTS:
            raise LeverError(400, "BadRequest", f"event must be one of: {', '.join(EVENTS)}")
        conf = body.get("configuration") or {}
        return url, event, conf.get("conditions") or {}

    @app.get("/v1/webhooks", dependencies=[api])
    def list_hooks(request: Request):
        return {"data": [store.webhooks.public(h) for h in store.webhooks.hooks.values()]}

    @app.post("/v1/webhooks", status_code=201, dependencies=[api])
    async def create_hook(request: Request):
        url, event, conditions = _check_hook(await _json(request))
        hook = store.webhooks.register(url, event, conditions, now_ms=int(clock() * 1000))
        return {"data": {"data": store.webhooks.public(hook, with_token=True)}}

    @app.delete("/v1/webhooks/{hook_id}", status_code=204, dependencies=[api])
    def delete_hook(hook_id: str):
        if not store.webhooks.remove(hook_id):
            raise NotFound(f"webhooks {hook_id} was not found")

    # --- local-only controls (not part of Lever's API) -------------------------------------
    @app.post("/_local/opportunities", status_code=201, dependencies=[api])
    async def local_create(request: Request):
        return {"data": store.create_opportunity(await _json(request))}

    @app.delete("/_local/opportunities/{opp_id}", status_code=204, dependencies=[api])
    def local_delete(opp_id: str):
        store.delete_opportunity(opp_id)

    @app.get("/_local/webhook-deliveries", dependencies=[api])
    def local_deliveries():
        return {"data": list(store.webhooks.history)}

    return app
