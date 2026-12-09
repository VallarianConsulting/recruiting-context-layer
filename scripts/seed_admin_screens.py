"""Fill a scratch Postgres for the admin screens, so they can be photographed and compared with the approved designs.

    python scripts/seed_admin_screens.py --server postgresql://user:pw@host:port/postgres --database rcl_admin_shots --mode world
    python scripts/seed_admin_screens.py --server ... --database rcl_admin_design --mode design

``world``   the generated sample world, landed through the real Lever sync and transcript ingest and run through the
            whole pipeline (stub embedder, rule-based model stand-in), plus a handful of near-duplicate pairs for the
            review queue. What the docs screenshots show.
``design``  rows shaped to read exactly like the approved designs (same people, counts, scores and dates), so the
            screens can be compared with the design images pixel by pixel. Every number on the page still comes
            from these rows.

Creates the database (dropping an old one of the same name), applies the migrations, prints the connection URL.
Run from the repository root with the package installed: it uses the generator and helpers the tests use.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # the tests' world helpers

MIGRATIONS = Path(__file__).resolve().parents[1] / "src" / "recruiting_context_layer" / "schema" / "migrations"


def create_database(server: str, name: str) -> str:
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')
        c.execute(f'create database "{name}"')
    parts = urlsplit(server)
    dsn = urlunsplit(parts._replace(path="/" + name))
    with psycopg.connect(dsn, autocommit=True) as c:
        for path in sorted(MIGRATIONS.glob("*.sql")):
            try:
                c.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
    return dsn


# --------------------------------------------------------------------------------------------------- world mode

def seed_world(dsn: str, lever_data_out: str | None) -> None:
    from recruiting_context_layer.pipeline import run_downstream
    from recruiting_context_layer.search import MODEL_DIM, StubEmbedder
    from tests.test_pipeline_world import RuleLLM, build_world, land, seed_searches

    with tempfile.TemporaryDirectory() as tmp:
        world = build_world(Path(tmp))
        land(dsn, world)
        with psycopg.connect(dsn) as conn:
            seed_searches(conn, world)
            conn.execute("update searches set notes = null")
        with psycopg.connect(dsn) as conn:
            result = run_downstream(conn, embedder=StubEmbedder(dim=MODEL_DIM), llm=RuleLLM())
            if not result.ok:
                raise SystemExit(f"pipeline errors: {result.errors}")
        if lever_data_out:
            Path(lever_data_out).write_text(json.dumps(world.lever_data))
    add_review_pairs(dsn)
    with psycopg.connect(dsn) as conn:
        conn.execute("insert into dead_letter (source, source_record_id, payload, error) values "
                     "('zoom', 'calls/2026-12-02-weekly.vtt', '{}', 'line 14: timestamp 00:61:02 is not valid')")
        conn.execute("update sync_state set last_success_at = now() - interval '3 minutes' where source = 'lever'")
        conn.execute("update sync_state set last_success_at = now() - interval '12 minutes' where source in ('zoom', 'corecruit')")
        conn.commit()


def add_review_pairs(dsn: str, how_many: int = 6) -> None:
    """Near-duplicates of existing candidates: the same phone, a short form of the first name, another email address."""
    from recruiting_context_layer.identity.apply import _mint_person
    from recruiting_context_layer.identity.nicknames import NICK_TO_CANONICAL

    short_for = {}
    for nick, canon in NICK_TO_CANONICAL.items():
        short_for.setdefault(canon, nick)
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("select i.source_record_id, i.display_name, i.phone, i.email, i.person_id from identities i "
                            "where i.source = 'lever' and i.phone is not null and i.display_name is not null order by i.source_record_id").fetchall()
        made = 0
        for rid, name, phone, email, pid in rows:
            first, _, rest = name.partition(" ")
            nick = short_for.get(first.lower())
            if not nick or not rest or made >= how_many:
                continue
            new_rid = f"msg-{made}-{rid[:8]}"
            new_pid = _mint_person(conn, f"{nick.title()} {rest}")
            conn.execute("insert into identities (person_id, source, source_record_id, kind, display_name, email, phone, occurred_at) "
                         "values (%s, 'gmail', %s, 'message_participant', %s, %s, %s, now() - interval '5 days')",
                         (new_pid, new_rid, f"{nick.title()} {rest}", f"{nick}.{rest.split()[-1]}@mail.example".lower(), phone))
            conn.execute("insert into identity_review (record_a_source, record_a_id, record_b_source, record_b_id, score) "
                         "values ('gmail', %s, 'lever', %s, %s)", (new_rid, rid, round(0.62 + 0.04 * made, 2)))
            made += 1
        conn.commit()
    if made == 0:
        raise SystemExit("no candidate with a short-form first name and a phone in this world")


# --------------------------------------------------------------------------------------------------- design mode

def seed_design(dsn: str) -> None:
    """Rows that read like the approved designs. Counts come from bulk inserts; named people from explicit rows."""
    with psycopg.connect(dsn) as conn:
        ex = conn.execute
        ex("insert into people (id_code, display_name) select 'C-' || lpad(i::text, 6, '0'), 'Candidate ' || i from generate_series(1, 3000) i")
        named = {1842: "Jonathan Reyes", 2977: "Jon Reyes", 417: "Priya Natarajan", 1203: "Marcus Holt", 2551: "Elena Brandt"}
        pid = {}
        for n, name in named.items():
            pid[n] = ex("update people set display_name = %s where id_code = %s returning id", (name, f"C-{n:06d}")).fetchone()[0]
        co = ex("insert into companies (name, industry, city) values ('payments startup', 'payments', 'Austin') returning id").fetchone()[0]
        search = ex("insert into searches (company_id, role_title, status, opened_at, notes) values (%s, 'Head of Engineering', 'open', now() - interval '20 days', "
                    "'$240–280k · must have led 30+ engineers') returning id", (co,)).fetchone()[0]
        ids_ = {1842: ("lever", "ref-lever-1842", "candidate_record", "j.reyes@northgate.io", "(512) 555-0148"),
                2977: ("gmail", "ref-gmail-2977", "message_participant", "jonreyes.dev@gmail.com", "(512) 555-0148")}
        for n, (src, rid, kind, email, phone) in ids_.items():
            ex("insert into identities (person_id, source, source_record_id, kind, display_name, email, phone, occurred_at) values (%s,%s,%s,%s,%s,%s,%s, now() - interval '30 days')",
               (pid[n], src, rid, kind, named[n], email, phone))
        ex("insert into identity_review (record_a_source, record_a_id, record_b_source, record_b_id, score, created_at) "
           "values ('lever', 'ref-lever-1842', 'gmail', 'ref-gmail-2977', 0.83, now() - interval '30 days')")
        ex("insert into identity_review (record_a_source, record_a_id, record_b_source, record_b_id, score) "
           "select 'lever', 'bulk-a-' || i, 'gmail', 'bulk-b-' || i, 0.55 from generate_series(1, 796) i")
        # one conversation per named person: a chunk with its date and kind, and the person's role as accepted facts
        convo = {1842: ("email", "gmail", "2026-11-30", "VP Engineering", "Northgate"), 2977: ("email", "gmail", "2026-12-04", "Head of Eng", "Northgate"),
                 417: ("transcript", "zoom", "2026-11-28", "VP Engineering", "Ledgerline"), 1203: ("email", "gmail", "2026-12-02", "Director of Eng", "Paystream"),
                 2551: ("transcript", "zoom", "2026-11-19", "Head of Platform", "Finch Pay")}
        chunk = {}
        for n, (kind, src, day, title, employer) in convo.items():
            iid = ex("insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) values (%s,%s,%s,'[]',%s,%s) returning id",
                     (kind, f"{day}T10:00:00Z", f"Conversation {n}", src, f"ref-conv-{n}")).fetchone()[0]
            did = ex("insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) values (%s,%s,%s,'plain',%s,%s,%s) returning id",
                     (iid, src, f"ref-conv-{n}", f"Conversation {n}", f"{title} at {employer}.", f"{day}T10:00:00Z")).fetchone()[0]
            chunk[n] = ex("insert into chunks (document_id, seq, content, source, thread_id, occurred_at, person_ids, resolved) values (%s,0,%s,%s,%s,%s,%s::uuid[],true) returning id",
                          (did, f"{title} at {employer}.", src, f"t-{n}", f"{day}T10:00:00Z", [pid[n]])).fetchone()[0]
            for field, value in (("current_title", title), ("current_company", employer)):
                ex("insert into extractions (document_id, chunk_id, person_id, field, value, confidence, review_state) values (%s,%s,%s,%s,%s,0.95,'auto')",
                   (did, chunk[n], pid[n], field, json.dumps({"value": value, "citations": [str(chunk[n])]})))
        ex("insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
           "select 'email', now() - (i % 60) * interval '1 day', 'Thread ' || i, '[]', 'gmail', 'bulk-' || i from generate_series(1, 23595) i")
        # profiles: the search's scored shortlist plus the rest of the 50 checked
        ex("insert into person_profiles (person_id, profile_text, model) select id, 'profile', 'design' from people "
           "where id_code in ('C-000417', 'C-001203', 'C-002551') or id in (select id from people order by id_code limit 47)")
        shortlist = [
            (417, 91, 1, (0.92, 0.88, 0.84, 0.79), [], ["Led 42 engineers in payments", "open to Austin", "wants ~$260k"]),
            (1203, 87, 2, (0.90, 0.81, 0.52, 0.74), ["won't relocate"], ["Payments platform, 35-person org", "\"not moving before Q2\""]),
            (2551, 84, 3, (0.86, 0.83, 0.44, 0.80), ["above range"], ["Led 31 engineers", "asking $310k"]),
        ]
        for n, score, rank, (sk, ex_, wa, ev), flags, facts in shortlist:
            rationale = {"rank": rank, "cosine": score / 100, "summary": "design shortlist", "flags": flags,
                         "domain_scores": {"skills": sk, "experience": ex_, "wants": wa, "evidence": ev},
                         "facts": [{"fact": f, "chunk_id": str(chunk[n])} for f in facts]}
            ex("insert into scores (person_id, search_id, score, model_version, rationale, scored_at) values (%s,%s,%s,'design',%s, now() - interval '2 days')",
               (pid[n], search, score, json.dumps(rationale)))
        # sources: who synced when, what landed in the last day, and the count checks
        for src, minutes in (("lever", 4), ("gmail", 2), ("calendar", 2)):
            ex("insert into sync_state (source, last_success_at, records_seen) values (%s, now() - %s * interval '1 minute', 1)", (src, minutes))
        for src, rtype, n in (("lever", "opportunity", 38), ("gmail", "message", 412), ("calendar", "event", 27)):
            ex("insert into raw_records (source, source_record_id, record_type, payload, payload_hash, fetched_at) "
               "select %s, %s || '-' || i, %s, '{}', 'h', now() - interval '3 hours' from generate_series(1, %s) i", (src, src, rtype, n))
            ex("insert into pipeline_state (stage, key, signature, status, detail) values ('source_check', %s, 'match', 'ok', %s)",
               (src, json.dumps({"match": True, "detail": ""})))
        files = {f"calls/t{i}.vtt": {"fingerprint": f"f{i}", "record_id": f"ref-call-{i}"} for i in range(9)}
        ex("insert into sync_state (source, cursor, last_success_at, records_seen) values ('zoom', %s, now() - interval '48 minutes', 9)",
           (json.dumps({"kind": "transcript-manifest", "files": files}),))
        ex("insert into raw_records (source, source_record_id, record_type, payload, payload_hash, fetched_at) "
           "select 'zoom', 'ref-call-' || i, 'transcript', '{}', 'h', now() - interval '2 hours' from generate_series(0, 8) i")
        ex("insert into pipeline_state (stage, key, signature, status, updated_at) values ('rescore', %s, 's', 'ok', now() - interval '1 hour')", (str(search),))
        ex("insert into dead_letter (source, source_record_id, payload, error) select 'scores', 'person-' || i, '{}', 'could not score: no profile text' from generate_series(1, 2) i")
        conn.commit()


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--server", required=True, help="a URL that can create databases, e.g. postgresql://postgres:pw@127.0.0.1:5432/postgres")
    p.add_argument("--database", required=True, help="name of the scratch database to (re)create")
    p.add_argument("--mode", choices=("world", "design"), required=True)
    p.add_argument("--lever-data", help="world mode: also write the Lever-compatible server's data file here")
    a = p.parse_args()
    started = time.time()
    dsn = create_database(a.server, a.database)
    if a.mode == "world":
        seed_world(dsn, a.lever_data)
    else:
        seed_design(dsn)
    print(dsn)
    print(f"seeded in {time.time() - started:.0f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
