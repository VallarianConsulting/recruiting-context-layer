"""In-memory data store with Lever-shaped objects and change events."""

from __future__ import annotations

import base64
import copy
import json
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

from .webhooks import Webhooks


class FixtureError(ValueError):
    """The data file is missing, malformed or inconsistent."""


class NotFound(LookupError):
    pass


class BadRequest(ValueError):
    pass


def encode_cursor(key: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode().rstrip("=")


def decode_cursor(token: str) -> tuple:
    try:
        key = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        if isinstance(key, list) and len(key) == 2 and isinstance(key[0], int) and isinstance(key[1], str):
            return (key[0], key[1])
    except Exception:
        pass
    raise BadRequest("offset is not a token returned by a previous response")


def paginate(items: list, key_fn: Callable, limit: int, offset: str | None) -> dict:
    """Keyset pagination: stable while records are added, changed or removed between pages."""
    ordered = sorted(items, key=key_fn)
    if offset is not None:
        after = decode_cursor(offset)
        ordered = [i for i in ordered if key_fn(i) > after]
    page = ordered[:limit]
    out: dict = {"data": page, "hasNext": len(ordered) > limit}
    if out["hasNext"]:
        out["next"] = encode_cursor(list(key_fn(page[-1])))
    return out


class Store:
    def __init__(self, data: dict, clock_ms: Callable[[], int], webhooks: Webhooks):
        self._clock, self.webhooks = clock_ms, webhooks
        self._lock = threading.RLock()
        self._validate(data)
        self.stages = copy.deepcopy(data["stages"])
        self.archive_reasons = copy.deepcopy(data.get("archiveReasons", []))
        self.contacts = {c["id"]: copy.deepcopy(c) for c in data.get("contacts", [])}
        self.opportunities = {o["id"]: copy.deepcopy(o) for o in data["opportunities"]}
        self.notes: dict[str, list[dict]] = {k: copy.deepcopy(v) for k, v in data.get("notes", {}).items()}
        self.deleted: list[dict] = []

    @classmethod
    def from_file(cls, path: str | Path, clock_ms: Callable[[], int], webhooks: Webhooks) -> "Store":
        try:
            data = json.loads(Path(path).read_text())
        except FileNotFoundError:
            raise FixtureError(f"data file not found: {path}") from None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FixtureError(f"data file {path} is not valid JSON: {exc}") from None
        return cls(data, clock_ms, webhooks)

    @staticmethod
    def _validate(data) -> None:
        if not isinstance(data, dict):
            raise FixtureError("data file must be a JSON object")
        for key in ("stages", "opportunities"):
            if not isinstance(data.get(key), list):
                raise FixtureError(f"data file needs a list under {key!r}")
        stage_ids = {s.get("id") for s in data["stages"]}
        contact_ids = {c.get("id") for c in data.get("contacts", [])}
        seen = set()
        for o in data["opportunities"]:
            for f in ("id", "createdAt", "updatedAt", "stage", "contact"):
                if f not in o:
                    raise FixtureError(f"opportunity {o.get('id')!r} is missing {f!r}")
            if o["id"] in seen:
                raise FixtureError(f"duplicate opportunity id {o['id']}")
            seen.add(o["id"])
            if o["stage"] not in stage_ids:
                raise FixtureError(f"opportunity {o['id']} references unknown stage {o['stage']}")
            if o["contact"] not in contact_ids:
                raise FixtureError(f"opportunity {o['id']} references unknown contact {o['contact']}")

    # --- reads -------------------------------------------------------------------------
    def _get(self, opp_id: str) -> dict:
        try:
            return self.opportunities[opp_id]
        except KeyError:
            raise NotFound(f"opportunities {opp_id} was not found") from None

    def render(self, opp: dict, expand: set[str]) -> dict:
        out = copy.deepcopy(opp)
        if "stage" in expand:
            out["stage"] = copy.deepcopy(next(s for s in self.stages if s["id"] == opp["stage"]))
        if "contact" in expand:
            out["contact"] = copy.deepcopy(self.contacts[opp["contact"]])
        return out

    def get_opportunity(self, opp_id: str, expand: set[str]) -> dict:
        with self._lock:
            return self.render(self._get(opp_id), expand)

    def list_opportunities(self, flt, expand: set[str], limit: int, offset: str | None) -> dict:
        with self._lock:
            items = [o for o in self.opportunities.values() if flt(o)]
            page = paginate(items, lambda o: (-o["createdAt"], o["id"]), limit, offset)
            page["data"] = [self.render(o, expand) for o in page["data"]]
            return page

    def list_deleted(self, start: int | None, end: int | None, limit: int, offset: str | None) -> dict:
        with self._lock:
            items = [d for d in self.deleted if (start is None or d["deletedAt"] >= start)
                     and (end is None or d["deletedAt"] <= end)]
            return paginate(items, lambda o: (-o["deletedAt"], o["id"]), limit, offset)

    def get_contact(self, contact_id: str) -> dict:
        with self._lock:
            try:
                return copy.deepcopy(self.contacts[contact_id])
            except KeyError:
                raise NotFound(f"contacts {contact_id} was not found") from None

    def list_notes(self, opp_id: str, limit: int, offset: str | None) -> dict:
        with self._lock:
            self._get(opp_id)
            items = [n for n in self.notes.get(opp_id, []) if not n.get("deletedAt")]
            return paginate(items, lambda n: (-n["createdAt"], n["id"]), limit, offset)

    def get_note(self, opp_id: str, note_id: str) -> dict:
        with self._lock:
            self._get(opp_id)
            for n in self.notes.get(opp_id, []):
                if n["id"] == note_id and not n.get("deletedAt"):
                    return copy.deepcopy(n)
            raise NotFound(f"notes {note_id} was not found")

    def list_stages(self, limit: int, offset: str | None) -> dict:
        with self._lock:
            order = {s["id"]: i for i, s in enumerate(self.stages)}
            return paginate(self.stages, lambda s: (order[s["id"]], s["id"]), limit, offset)

    def get_stage(self, stage_id: str) -> dict:
        for s in self.stages:
            if s["id"] == stage_id:
                return copy.deepcopy(s)
        raise NotFound(f"stages {stage_id} was not found")

    def list_archive_reasons(self, limit: int, offset: str | None) -> dict:
        order = {s["id"]: i for i, s in enumerate(self.archive_reasons)}
        return paginate(self.archive_reasons, lambda s: (order[s["id"]], s["id"]), limit, offset)

    # --- mutations (each bumps updatedAt and fires the documented webhook) ---------------
    def _touch(self, opp: dict, now: int) -> None:
        opp["updatedAt"] = max(now, (opp.get("updatedAt") or 0) + 1)

    def _ids(self, opp: dict) -> dict:
        return {"opportunityId": opp["id"], "candidateId": opp["id"], "contactId": opp["contact"]}

    def add_note(self, opp_id: str, value: str, secret: bool = False, score: int | None = None,
                 created_at: int | None = None, user: str | None = None) -> str:
        with self._lock:
            opp = self._get(opp_id)
            now = self._clock()
            created = created_at if created_at is not None else now
            if created > now:
                raise BadRequest("createdAt cannot be in the future")
            note = {
                "id": str(uuid.uuid4()), "text": value, "user": user, "secret": secret,
                "createdAt": created, "completedAt": created, "deletedAt": None,
                "fields": [{"type": "note", "text": "Note", "value": value, "createdAt": created,
                            "user": user, "score": score, "stage": opp["stage"]}],
            }
            self.notes.setdefault(opp_id, []).append(note)
            opp["lastInteractionAt"] = now
            self._touch(opp, now)
            return note["id"]

    def change_stage(self, opp_id: str, stage_id: str) -> dict:
        with self._lock:
            opp = self._get(opp_id)
            if not any(s["id"] == stage_id for s in self.stages):
                raise NotFound(f"stages {stage_id} was not found")
            old, now = opp["stage"], self._clock()
            if old == stage_id:
                return copy.deepcopy(opp)
            idx = next(i for i, s in enumerate(self.stages) if s["id"] == stage_id)
            opp["stage"] = stage_id
            opp.setdefault("stageChanges", []).append(
                {"toStageId": stage_id, "toStageIndex": idx, "updatedAt": now, "userId": None})
            opp["lastAdvancedAt"] = now
            self._touch(opp, now)
            self.webhooks.fire("candidateStageChange",
                               {**self._ids(opp), "fromStageId": old, "toStageId": stage_id},
                               opp.get("origin"), now)
            return copy.deepcopy(opp)

    def set_archived(self, opp_id: str, reason_id: str | None) -> dict:
        with self._lock:
            opp = self._get(opp_id)
            reason = None
            if reason_id is not None:
                reason = next((r for r in self.archive_reasons if r["id"] == reason_id), None)
                if reason is None:
                    raise NotFound(f"archive_reasons {reason_id} was not found")
            now = self._clock()
            before = copy.deepcopy(opp.get("archived")) or None
            if before and before.get("archivedAt") is None:
                before = None
            after = {"archivedAt": now, "reason": reason_id} if reason_id else None
            opp["archived"] = after or {"archivedAt": None, "reason": None}
            self._touch(opp, now)
            self.webhooks.fire("candidateArchiveChange",
                               {**self._ids(opp), "fromArchived": before, "toArchived": after},
                               opp.get("origin"), now)
            if reason and reason.get("type") == "hired":
                self.webhooks.fire("candidateHired", self._ids(opp), opp.get("origin"), now)
            return copy.deepcopy(opp)

    def delete_opportunity(self, opp_id: str) -> None:
        with self._lock:
            opp = self._get(opp_id)
            now = self._clock()
            del self.opportunities[opp_id]
            self.deleted.append({"id": opp_id, "name": opp.get("name"), "contact": opp["contact"],
                                 "deletedAt": now, "deletedBy": None})
            self.notes.pop(opp_id, None)
            self.webhooks.fire("candidateDeleted", {**self._ids(opp), "deletedBy": None},
                               opp.get("origin"), now)

    def create_opportunity(self, payload: dict) -> dict:
        with self._lock:
            now = self._clock()
            contact_id = payload.get("contact")
            if contact_id is None:
                contact_id = str(uuid.uuid4())
                self.contacts[contact_id] = {
                    "id": contact_id, "name": payload.get("name"), "headline": payload.get("headline"),
                    "location": payload.get("location"), "emails": payload.get("emails", []),
                    "phones": payload.get("phones", []), "isAnonymized": False}
            elif contact_id not in self.contacts:
                raise NotFound(f"contacts {contact_id} was not found")
            stage = payload.get("stage") or self.stages[0]["id"]
            if not any(s["id"] == stage for s in self.stages):
                raise NotFound(f"stages {stage} was not found")
            opp = {
                "id": str(uuid.uuid4()), "name": payload.get("name") or self.contacts[contact_id]["name"],
                "headline": payload.get("headline"), "contact": contact_id, "stage": stage,
                "stageChanges": [], "confidentiality": "non-confidential",
                "location": payload.get("location"), "emails": payload.get("emails", []),
                "phones": payload.get("phones", []), "links": payload.get("links", []),
                "tags": payload.get("tags", []), "sources": payload.get("sources", []),
                "origin": payload.get("origin", "applied"), "owner": payload.get("owner"),
                "followers": [], "applications": [], "archived": {"archivedAt": None, "reason": None},
                "createdAt": now, "updatedAt": now, "lastInteractionAt": now, "lastAdvancedAt": now,
                "snoozedUntil": None, "isAnonymized": False,
            }
            app_id = str(uuid.uuid4())
            opp["applications"] = [app_id]
            self.opportunities[opp["id"]] = opp
            self.webhooks.fire("applicationCreated", {**self._ids(opp), "applicationId": app_id},
                               opp["origin"], now)
            return copy.deepcopy(opp)
