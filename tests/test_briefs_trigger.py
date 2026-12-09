"""Trigger logic with a scripted connection: which meetings count, who is generated, what a failure does."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("pydantic")

from recruiting_context_layer.briefs import trigger  # noqa: E402
from recruiting_context_layer.briefs.config import BriefConfig, SpendTracker  # noqa: E402
from recruiting_context_layer.briefs.model import Bundle, Document  # noqa: E402
from recruiting_context_layer.briefs.trigger import Meeting, run_trigger  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


class Cur:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None


class FakeConn:
    """Answers the meeting query from a list, honouring the window the code passes in."""

    def __init__(self, meetings):
        self.meetings, self.windows = meetings, []

    def execute(self, sql, params=()):
        if "from interactions i" in sql:
            lo, hi = params
            self.windows.append((lo, hi))
            return Cur(sorted((m for m in self.meetings if lo <= m[3] < hi), key=lambda m: (m[3], m[0])))
        return Cur([])      # no person_redirects row


def m(i, pid, hours):
    return (f"i{i}", pid, f"C-00000{pid[-1]}", NOW + timedelta(hours=hours), f"call {i}")


def test_window_is_now_inclusive_to_now_plus_hours_exclusive():
    conn = FakeConn([m(1, "p1", 0), m(2, "p2", 23.99), m(3, "p3", 24), m(4, "p4", -0.01), m(5, "p5", 30)])
    got = trigger.upcoming_meetings(conn, NOW, 24)
    assert [x.person_id for x in got] == ["p1", "p2"]
    assert conn.windows == [(NOW, NOW + timedelta(hours=24))]


def test_window_follows_the_configured_hours():
    conn = FakeConn([m(1, "p1", 5), m(2, "p2", 40)])
    assert [x.person_id for x in trigger.upcoming_meetings(conn, NOW, 6)] == ["p1"]
    assert [x.person_id for x in trigger.upcoming_meetings(conn, NOW, 48)] == ["p1", "p2"]


def test_a_candidate_in_two_meetings_appears_once_at_the_earliest():
    conn = FakeConn([m(1, "p1", 10), m(2, "p1", 3)])
    got = trigger.upcoming_meetings(conn, NOW, 24)
    assert len(got) == 1 and got[0].interaction_id == "i2"


@pytest.fixture
def wired(monkeypatch):
    saved, logged = [], []
    monkeypatch.setattr(trigger, "load_bundle", lambda conn, pid, n: Bundle(pid, "C-1", "X"))

    def fake_build(bundle, client, cfg, spend):
        if bundle.person_id == "boom":
            raise RuntimeError("model failed")
        spend.add(type("U", (), {"cost_usd": 0.5, "prompt_tokens": 1, "completion_tokens": 1})())
        return Document("candidate_brief", bundle.person_id, "t")

    monkeypatch.setattr(trigger, "build_candidate_brief", fake_build)
    monkeypatch.setattr(trigger, "save_brief", lambda conn, doc, reason, iid: saved.append((doc.subject_id, reason, iid)))
    monkeypatch.setattr(trigger, "log_run", lambda conn, doc, kind, sid, model, reason, status, detail="": logged.append((sid, status)))
    return saved, logged


def test_only_missing_or_stale_briefs_are_generated(monkeypatch, wired):
    saved, _ = wired
    monkeypatch.setattr(trigger, "needs_brief", lambda conn, pid: pid != "p2")
    conn = FakeConn([m(1, "p1", 1), m(2, "p2", 2), m(3, "p3", 3)])
    res = run_trigger(conn, NOW, lambda: object(), BriefConfig(window_hours=24), spend=SpendTracker())
    assert [(r.meeting.person_id, r.status) for r in res] == [("p1", "generated"), ("p2", "fresh"), ("p3", "generated")]
    assert [s[0] for s in saved] == ["p1", "p3"] and saved[0][1:] == ("meeting", "i1")


def test_force_regenerates_fresh_briefs(monkeypatch, wired):
    saved, _ = wired
    monkeypatch.setattr(trigger, "needs_brief", lambda conn, pid: False)
    res = run_trigger(FakeConn([m(1, "p1", 1)]), NOW, lambda: object(), BriefConfig(), force=True, spend=SpendTracker())
    assert res[0].status == "generated" and len(saved) == 1


def test_one_failure_is_logged_and_the_rest_continue(monkeypatch, wired):
    saved, logged = wired
    monkeypatch.setattr(trigger, "needs_brief", lambda conn, pid: True)
    conn = FakeConn([("i1", "boom", "C-000001", NOW + timedelta(hours=1), "a"), m(2, "p2", 2)])
    res = run_trigger(conn, NOW, lambda: object(), BriefConfig(), spend=SpendTracker())
    assert [r.status for r in res] == ["failed", "generated"]
    assert logged == [("boom", "failed")] and [s[0] for s in saved] == ["p2"]


def test_spend_cap_stops_the_batch(monkeypatch, wired):
    saved, logged = wired
    monkeypatch.setattr(trigger, "needs_brief", lambda conn, pid: True)

    def capped(bundle, client, cfg, spend):
        spend.check()
        spend.add(type("U", (), {"cost_usd": 0.5, "prompt_tokens": 0, "completion_tokens": 0})())
        return Document("candidate_brief", bundle.person_id, "t")

    monkeypatch.setattr(trigger, "build_candidate_brief", capped)
    conn = FakeConn([m(1, "p1", 1), m(2, "p2", 2), m(3, "p3", 3)])
    res = run_trigger(conn, NOW, lambda: object(), BriefConfig(), spend=SpendTracker(cap_usd=0.5))
    assert [r.status for r in res] == ["generated", "cap_reached"]      # the third meeting is never tried
    assert logged == [("p2", "skipped")]
