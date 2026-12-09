"""Test support for the pipeline tests: a small generated world, landed through the real connectors, and the stubs.

Not a test module (it holds no tests); the e2e and stage tests import from it.
"""

from __future__ import annotations

import html
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import psycopg

from recruiting_context_layer.extraction.client import LLMResponse, Usage
from recruiting_context_layer.generator.world import Scale, make_world
from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

# Big enough that identity resolution trains Splink (it needs 200 identity records): ~150 Lever records plus the
# transcript speakers. Still a few seconds of generation.
WORLD_SCALE = Scale(candidates=150, companies=8, searches=6, emails=60, meetings=90, transcripts=40, staff=5,
                    labeled_documents=10)
WORLD_SEED = 20261208
NS = uuid.UUID("5d1c0f3e-0000-4000-8000-00000000b002")


def scratch_db(database_url: str, tag: str) -> tuple[str, str]:
    """A fresh database with every migration applied. Returns (name, dsn)."""
    name = f"rcl_pipe_{tag}_{abs(hash(tag)) % 10**6}"
    with psycopg.connect(database_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')
        c.execute(f'create database "{name}"')
    dsn = _scratch_dsn(database_url, name)
    with psycopg.connect(dsn, autocommit=True) as c:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            try:
                c.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
    return name, dsn


def drop_db(database_url: str, name: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')


def has_pgvector(dsn: str) -> bool:
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute("select 1 from information_schema.tables where table_name = 'person_profiles'").fetchone() is not None


@dataclass
class World:
    lever_data: dict
    transcripts_dir: Path
    companies: list[dict]
    searches: list[dict]
    n_candidates: int
    n_transcripts: int


def _uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def build_world(root: Path, *, scale: Scale = WORLD_SCALE, seed: int = WORLD_SEED) -> World:
    """Generate the world and shape it for the connectors: a Lever-API-compatible data file (one opportunity per
    generated candidate, a few notes) and a transcript drop directory in the formats the importers read."""
    world, _truth = make_world(seed, scale)
    base = 1_760_000_000_000
    stages = [{"id": _uid("stage-0"), "text": "New lead"}, {"id": _uid("stage-1"), "text": "Recruiter Screen"}]
    contacts, opps, notes = [], [], {}
    for i, line in enumerate(sorted(world["lever/candidates.jsonl"].splitlines())):
        c = json.loads(line)
        emails = [e["value"] for e in c.get("emails", [])]
        links = [u["value"] for u in c.get("urls", []) if u.get("value")]
        created = base + i * 3_600_000
        contact = _uid(f"contact-{c['id']}")
        contacts.append({"id": contact, "name": c["name"], "headline": c.get("company") or "", "emails": emails,
                         "phones": [p["value"] for p in c.get("phoneNumbers", [])], "isAnonymized": False})
        opps.append({
            "id": c["id"], "name": c["name"], "headline": c.get("company") or "", "contact": contact,
            "stage": stages[i % 2]["id"], "stageChanges": [], "confidentiality": "non-confidential",
            "location": "", "emails": emails, "phones": [p["value"] for p in c.get("phoneNumbers", [])],
            "links": links, "tags": [], "sources": ["import"], "origin": "sourced", "owner": None, "followers": [],
            "applications": [], "archived": {"archivedAt": None, "reason": None}, "createdAt": created,
            "updatedAt": created + 1000, "lastInteractionAt": created, "lastAdvancedAt": created,
            "snoozedUntil": None, "isAnonymized": False})
        if i % 10 == 0:
            notes[c["id"]] = [{"id": _uid(f"note-{c['id']}"), "text": "Spoke briefly; wants to hear about senior roles.",
                               "user": None, "secret": False, "createdAt": created + 2000, "completedAt": created + 2000,
                               "deletedAt": None, "fields": []}]
    data = {"stages": stages, "archiveReasons": [], "contacts": contacts, "opportunities": opps, "notes": notes}

    tdir = root / "transcripts"
    tdir.mkdir(parents=True)
    n_t = 0
    for rel, text in sorted(world.items()):
        if rel.startswith(("zoom/transcripts/", "corecruit/transcripts/")):   # already in the vendor formats
            (tdir / Path(rel).name).write_text(text, encoding="utf-8")
            n_t += 1
            if rel.startswith("corecruit/"):
                when = json.loads(text)["created_at"]
                (tdir / (Path(rel).name + ".meta.json")).write_text(json.dumps({"occurred_at": when}), encoding="utf-8")
    companies = [json.loads(l) for l in world["companies.jsonl"].splitlines() if l.strip()]
    searches = [json.loads(l) for l in world["searches.jsonl"].splitlines() if l.strip()]
    return World(data, tdir, companies, searches, len(opps), n_t)


def seed_searches(conn, world: World) -> int:
    """The world's client companies and searches (no connector delivers these yet); every search is opened."""
    ids = {}
    for c in world.companies:
        ids[c["id"]] = conn.execute(
            "insert into companies (name, domain, industry, city, country, employee_count) values (%s,%s,%s,%s,%s,%s) "
            "on conflict (name) do update set industry = excluded.industry returning id",
            (c["name"], c.get("domain"), c.get("industry"), c.get("city"), c.get("country"), c.get("employee_count"))).fetchone()[0]
    for s in world.searches:
        conn.execute("insert into searches (company_id, role_title, status, opened_at, lead_recruiter) "
                     "values (%s,%s,'open',%s,%s)", (ids[s["company_id"]], s["role"], s.get("opened_at"), s.get("lead_recruiter")))
    conn.commit()
    return len(world.searches)


def land(dsn: str, world: World) -> None:
    """Run the Lever sync (against the in-process compatible server) and the transcript ingest, both for real."""
    from fastapi.testclient import TestClient

    from recruiting_context_layer.connectors.lever import LeverClient, run_sync
    from recruiting_context_layer.connectors.transcripts import ingest_dir
    from recruiting_context_layer.lever_compat import Store, create_app
    from recruiting_context_layer.lever_compat.webhooks import Webhooks

    key = "pipeline-test-key"
    store = Store(world.lever_data, lambda: int(time.time() * 1000), Webhooks(sender=lambda *a: 200, synchronous=True))
    api = TestClient(create_app(store, [key], rate=10_000, burst=10_000), base_url="http://lever.test/v1")
    api.auth = (key, "")
    with psycopg.connect(dsn) as conn:
        res = run_sync(conn, LeverClient(api, sleeper=lambda s: None), page_size=50)
    assert res.status == "ok", res
    ingest_dir(world.transcripts_dir, dsn)


# ------------------------------------------------------------------------------------------ the stub model

_CHUNK = re.compile(r'<chunk id="([^"]+)" author="[^"]*" role="(SUBJECT|OTHER PERSON)" date="[^"]*">\n(.*?)\n</chunk>', re.S)
_PATTERNS = {
    "current_company": re.compile(r"I'm at (?P<v>[^.]+?) now"),
    "current_title": re.compile(r"I'm currently an? (?P<v>[^.]+?)\."),
    "location": re.compile(r"I'm based in (?P<v>[^.]+?)\."),
}
_COMP = re.compile(r"\$(\d+)-(\d+)k base")
_RELOC_OPEN = re.compile(r"open to relocating")
_RELOC_NO = re.compile(r"not relocating")
_SKILLS = re.compile(r"recent work has been (?P<v>[^.]+)\.")


class RuleLLM:
    """A stand-in for the model: reads the rendered thread and answers the extraction schema from the subject's own
    words, citing the chunk each fact came from. No network, no key; counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, system: str, user: str, schema: dict) -> LLMResponse:
        self.calls += 1
        out: dict = {}
        for cid, role, raw in _CHUNK.findall(user):
            if role != "SUBJECT":
                continue
            text = html.unescape(raw)
            for field, pat in _PATTERNS.items():
                m = pat.search(text)
                if m and field not in out:
                    out[field] = {"value": m["v"].strip(), "citations": [cid], "confidence": 0.95, "evidence": m.group(0)}
            m = _COMP.search(text)
            if m and "compensation" not in out:
                out["compensation"] = {"amount_min": int(m[1]) * 1000, "amount_max": int(m[2]) * 1000, "currency": "USD",
                                       "period": "year", "citations": [cid], "confidence": 0.9, "evidence": m.group(0)}
            for pat, val in ((_RELOC_OPEN, "open"), (_RELOC_NO, "not_open")):
                m = pat.search(text)
                if m and "relocation" not in out:
                    out["relocation"] = {"value": val, "citations": [cid], "confidence": 0.9, "evidence": m.group(0)}
            m = _SKILLS.search(text)
            if m and "skills" not in out:
                parts = [p.strip() for p in re.split(r",| and ", m["v"]) if p.strip()]
                out["skills"] = {"values": parts, "citations": [cid], "confidence": 0.9, "evidence": m.group(0)}
        return LLMResponse(json.dumps(out), Usage(10, 10, 0.0))
