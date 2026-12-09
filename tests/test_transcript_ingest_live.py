"""Live tests for the transcript directory ingest. Gated on RCL_TEST_DATABASE_URL."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import psycopg
import pytest

from recruiting_context_layer.connectors.transcripts import IngestError, ingest_dir
from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

FIX = Path(__file__).parent / "fixtures" / "transcripts"
GOOD = ["zoom_interview_a.transcript.vtt", "meet_entries_a.json", "corecruit_export_a.json"]
BAD = ["zoom_bad_timestamp.vtt"]


@pytest.fixture(scope="module")
def admin_url(database_url):
    return database_url


@pytest.fixture()
def dsn(database_url, request):
    name = f"rcl_tx_{os.getpid()}_{abs(hash(request.node.name)) % 10**6}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}"')
        conn.execute(f'create database "{name}"')
    scratch = _scratch_dsn(database_url, name)
    with psycopg.connect(scratch, autocommit=True) as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            try:
                conn.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
    yield scratch
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


def _dir(tmp_path, names):
    d = tmp_path / "in"
    d.mkdir()
    for n in names:
        shutil.copy(FIX / n, d / n)
    return d


def _q(dsn, sql, *a):
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute(sql, a).fetchall()


def _snapshot(dsn):
    out = {}
    for t in ("raw_records", "interactions", "documents", "identities", "sync_state", "dead_letter"):
        out[t] = _q(dsn, f"select count(*) from {t}")[0][0]
    out["fetched"] = _q(dsn, "select max(fetched_at) from raw_records")[0][0]
    out["updated"] = _q(dsn, "select max(updated_at) from sync_state")[0][0]
    return out


def _state(dsn):
    return {
        "raw": _q(dsn, "select source, source_record_id, payload_hash, deleted_at is null from raw_records order by 1,2"),
        "inter": _q(dsn, "select source, source_record_id, occurred_at, participants from interactions order by 1,2"),
        "docs": _q(dsn, "select source, source_record_id, content from documents order by 1,2"),
        "ids": _q(dsn, "select source, source_record_id, display_name from identities order by 1,2"),
        "cursor": _q(dsn, "select source, cursor from sync_state order by 1"),
    }


def _no_dupes(dsn):
    for t in ("interactions", "documents", "identities"):
        assert _q(dsn, f"select source_record_id from {t} group by source, source_record_id having count(*)>1") == []


def test_ingest_lands_everything(dsn, tmp_path):
    d = _dir(tmp_path, GOOD)
    r = ingest_dir(d, dsn)
    assert sorted(r.ingested) == sorted(GOOD)
    assert {s for (s,) in _q(dsn, "select distinct source from raw_records")} == {"zoom", "meet", "corecruit"}
    assert _q(dsn, "select count(*) from raw_records where record_type='transcript'")[0][0] == 3
    assert _q(dsn, "select count(*) from interactions where kind='transcript'")[0][0] == 3
    assert _q(dsn, "select count(*) from documents where format='json'")[0][0] == 3
    payload = _q(dsn, "select payload from raw_records where source='zoom'")[0][0]
    assert payload["format"] == "zoom" and payload["filename"] == "zoom_interview_a.transcript.vtt"
    assert payload["text"] == (FIX / "zoom_interview_a.transcript.vtt").read_text()
    # one transcript_speaker identity per distinct non-None speaker, no people rows touched
    for src in ("zoom", "meet", "corecruit"):
        (parts,) = _q(dsn, "select participants from interactions where source=%s", src)[0]
        n = _q(dsn, "select count(*) from identities where source=%s and kind='transcript_speaker'", src)[0][0]
        assert n == len(parts) and n > 0
    assert _q(dsn, "select count(*) from people")[0][0] == 0
    _no_dupes(dsn)


def test_occurred_at_sidecar_else_mtime(dsn, tmp_path):
    d = _dir(tmp_path, ["zoom_interview_a.transcript.vtt", "corecruit_export_a.json"])
    (d / "zoom_interview_a.transcript.vtt.meta.json").write_text(json.dumps({"occurred_at": "2026-11-03T15:00:00+00:00"}))
    os.utime(d / "corecruit_export_a.json", (1_700_000_000, 1_700_000_000))
    ingest_dir(d, dsn)
    when = dict(_q(dsn, "select source, occurred_at from interactions"))
    assert when["zoom"].isoformat() == "2026-11-03T15:00:00+00:00"
    assert int(when["corecruit"].timestamp()) == 1_700_000_000
    srcs = dict(_q(dsn, "select source, payload->>'occurred_at_source' from raw_records"))
    assert srcs == {"zoom": "sidecar", "corecruit": "mtime"}


def test_bad_sidecar_is_dead_lettered(dsn, tmp_path):
    d = _dir(tmp_path, ["zoom_interview_a.transcript.vtt"])
    (d / "zoom_interview_a.transcript.vtt.meta.json").write_text(json.dumps({"occurred_at": "2026-11-03T15:00:00"}))
    r = ingest_dir(d, dsn)
    assert r.ingested == [] and len(r.dead_lettered) == 1
    assert "no time zone" in _q(dsn, "select error from dead_letter")[0][0]


def test_rerun_writes_nothing(dsn, tmp_path):
    d = _dir(tmp_path, GOOD)
    ingest_dir(d, dsn)
    before = _snapshot(dsn)
    r = ingest_dir(d, dsn)
    assert r.ingested == [] and sorted(r.skipped) == sorted(GOOD)
    assert _snapshot(dsn) == before


def test_changed_file_updates_in_place(dsn, tmp_path):
    d = _dir(tmp_path, GOOD)
    ingest_dir(d, dsn)
    f = d / "zoom_interview_a.transcript.vtt"
    f.write_text(f.read_text().rstrip() + "\n\n99\n00:09:00.000 --> 00:09:05.000\nNew Person: a brand new closing remark\n")
    r = ingest_dir(d, dsn)
    assert r.ingested == ["zoom_interview_a.transcript.vtt"]
    _no_dupes(dsn)
    assert _q(dsn, "select count(*) from interactions")[0][0] == 3
    assert _q(dsn, "select count(*) from documents")[0][0] == 3
    assert "brand new closing remark" in _q(dsn, "select content from documents where source='zoom'")[0][0]
    assert _q(dsn, "select count(*) from identities where display_name='New Person'")[0][0] == 1


def test_removed_file_soft_deletes_raw_and_mirrors(dsn, tmp_path):
    d = _dir(tmp_path, GOOD)
    ingest_dir(d, dsn)
    (d / "meet_entries_a.json").unlink()
    r = ingest_dir(d, dsn)
    assert r.removed == ["meet_entries_a.json"]
    assert _q(dsn, "select count(*) from raw_records where source='meet' and deleted_at is not null")[0][0] == 1
    assert _q(dsn, "select count(*) from documents where source='meet'")[0][0] == 0
    assert _q(dsn, "select count(*) from interactions where source='meet'")[0][0] == 0
    assert _q(dsn, "select count(*) from raw_records where deleted_at is null")[0][0] == 2
    # a second run is quiet, and putting the file back restores it
    assert ingest_dir(d, dsn).removed == []
    shutil.copy(FIX / "meet_entries_a.json", d / "meet_entries_a.json")
    ingest_dir(d, dsn)
    assert _q(dsn, "select count(*) from raw_records where deleted_at is not null")[0][0] == 0
    assert _q(dsn, "select count(*) from documents where source='meet'")[0][0] == 1
    _no_dupes(dsn)


def test_malformed_file_dead_letters_others_land(dsn, tmp_path):
    d = _dir(tmp_path, GOOD + BAD)
    r = ingest_dir(d, dsn)
    assert sorted(r.ingested) == sorted(GOOD) and r.dead_lettered == BAD
    (err, rid, payload) = _q(dsn, "select error, source_record_id, payload from dead_letter")[0]
    assert "zoom_bad_timestamp.vtt:" in err and rid == BAD[0]
    cursor = _q(dsn, "select cursor from sync_state where source='zoom'")[0][0]
    assert "zoom_bad_timestamp" not in cursor
    # unchanged bad file is not re-recorded; fixing it resolves the dead letter
    ingest_dir(d, dsn)
    assert _q(dsn, "select count(*) from dead_letter")[0][0] == 1
    shutil.copy(FIX / "zoom_interview_b.transcript.vtt", d / BAD[0])
    ingest_dir(d, dsn)
    assert _q(dsn, "select count(*) from dead_letter where resolved_at is null")[0][0] == 0
    assert _q(dsn, "select count(*) from interactions where source='zoom'")[0][0] == 2


def test_unknown_format_dead_letters(dsn, tmp_path):
    d = _dir(tmp_path, ["unknown_format.txt", "zoom_interview_a.transcript.vtt"])
    r = ingest_dir(d, dsn)
    assert r.dead_lettered == ["unknown_format.txt"] and len(r.ingested) == 1


class Boom(Exception):
    pass


def test_crash_resume_equals_clean_run(database_url, dsn, tmp_path):
    names = GOOD + ["zoom_interview_b.transcript.vtt", "meet_entries_b.json", "corecruit_export_b.json"]
    d = _dir(tmp_path, names)

    def crash(k, rel):
        if k == 2:
            raise Boom

    with pytest.raises(Boom):
        ingest_dir(d, dsn, after_file=crash)
    partial = _q(dsn, "select count(*) from interactions")[0][0]
    assert 0 < partial < len(names)
    ingest_dir(d, dsn)
    _no_dupes(dsn)

    clean = _scratch_dsn(database_url, f"rcl_tx_clean_{os.getpid()}")
    with psycopg.connect(database_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{clean.rsplit("/", 1)[1].split("?")[0]}"')
        c.execute(f'create database "{clean.rsplit("/", 1)[1].split("?")[0]}"')
    try:
        with psycopg.connect(clean, autocommit=True) as c:
            for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
                try:
                    c.execute(p.read_text())
                except psycopg.Error:
                    if p.name != "0005_vector.sql":
                        raise
        ingest_dir(d, clean)
        assert _state(dsn) == _state(clean)
    finally:
        with psycopg.connect(database_url, autocommit=True) as c:
            c.execute(f'drop database if exists "{clean.rsplit("/", 1)[1].split("?")[0]}" with (force)')


def test_off_state_missing_dir_writes_nothing(dsn, tmp_path):
    with pytest.raises(IngestError, match="does not exist"):
        ingest_dir(tmp_path / "nope", dsn)
    assert _snapshot(dsn)["raw_records"] == 0 and _snapshot(dsn)["sync_state"] == 0


def test_off_state_db_unreachable(tmp_path):
    d = _dir(tmp_path, GOOD[:1])
    with pytest.raises(IngestError, match="database unreachable"):
        ingest_dir(d, "postgresql://nobody@127.0.0.1:1/none")
