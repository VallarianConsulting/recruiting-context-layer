"""Lever-API-compatible local server: auth, pagination, filters, rate limit, webhooks, data file."""

import base64
import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from recruiting_context_layer.lever_compat import FixtureError, Store, create_app, verify_signature  # noqa: E402
from recruiting_context_layer.lever_compat.webhooks import Webhooks  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "lever_compat" / "lever_compat_small.json"
KEY = "test-key"
AUTH = {"Authorization": "Basic " + base64.b64encode(f"{KEY}:".encode()).decode()}


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def ms(self):
        return int(self.t * 1000)


class Env:
    def __init__(self, rate=1000.0, burst=1000):
        self.clock = Clock()
        self.sent = []
        self.hooks = Webhooks(sender=lambda url, body: self.sent.append((url, body)) or 200, synchronous=True)
        self.store = Store.from_file(FIXTURE, self.clock.ms, self.hooks)
        self.client = TestClient(create_app(self.store, [KEY], rate=rate, burst=burst, clock=self.clock))

    def get(self, path, **params):
        return self.client.get(path, params=params, headers=AUTH)

    def walk(self, path, limit, **params):
        ids, offset, pages = [], None, 0
        while True:
            q = {"limit": limit, **params, **({"offset": offset} if offset else {})}
            r = self.get(path, **q)
            assert r.status_code == 200, r.text
            body = r.json()
            ids += [x["id"] for x in body["data"]]
            pages += 1
            if not body["hasNext"]:
                assert "next" not in body
                return ids, pages
            offset = body["next"]


@pytest.fixture()
def env():
    return Env()


ALL_IDS = [o["id"] for o in json.loads(FIXTURE.read_text())["opportunities"] if o["confidentiality"] != "confidential"]


# --- pagination ---------------------------------------------------------------------------
@pytest.mark.parametrize("limit", [1, 7, 100])
def test_pagination_walks_every_record_exactly_once(env, limit):
    ids, pages = env.walk("/v1/opportunities", limit)
    assert sorted(ids) == sorted(ALL_IDS) and len(ids) == len(set(ids))
    assert pages == -(-len(ALL_IDS) // limit)


def test_pagination_stable_when_record_changes_between_pages(env):
    first = env.get("/v1/opportunities", limit=5).json()
    env.store.add_note(first["data"][0]["id"], "touch")
    rest, offset = [], first["next"]
    while offset:
        b = env.get("/v1/opportunities", limit=5, offset=offset).json()
        rest += [x["id"] for x in b["data"]]
        offset = b.get("next")
    seen = [x["id"] for x in first["data"]] + rest
    assert sorted(seen) == sorted(ALL_IDS) and len(seen) == len(set(seen))


@pytest.mark.parametrize("limit", ["0", "101", "-1", "abc"])
def test_limit_out_of_bounds_is_400(env, limit):
    r = env.get("/v1/opportunities", limit=limit)
    assert r.status_code == 400 and r.json()["code"] == "BadRequest"


@pytest.mark.parametrize("path", ["/v1/opportunities", "/v1/stages"])
def test_bad_cursor_is_400_not_empty(env, path):
    for bad in ["garbage", "0.123.abc", base64.urlsafe_b64encode(b'{"a":1}').decode()]:
        r = env.get(path, offset=bad)
        assert r.status_code == 400, (bad, r.text)
        assert "offset" in r.json()["message"]


def test_envelope_shape(env):
    body = env.get("/v1/opportunities", limit=2).json()
    assert set(body) == {"data", "hasNext", "next"} and body["hasNext"] is True
    assert env.get("/v1/opportunities/" + ALL_IDS[0]).json()["data"]["id"] == ALL_IDS[0]


# --- auth -----------------------------------------------------------------------------------
def test_missing_or_wrong_key_is_401(env):
    bad = "Basic " + base64.b64encode(b"nope:").decode()
    for headers in ({}, {"Authorization": bad}, {"Authorization": "Bearer x"}, {"Authorization": "Basic !!!"}):
        r = env.client.get("/v1/opportunities", headers=headers)
        assert r.status_code == 401
        assert r.json()["code"] == "Unauthorized" and r.headers["www-authenticate"].startswith("Basic")
    assert env.client.post("/v1/opportunities/x/notes", json={"value": "a"}).status_code == 401


def test_unknown_id_is_lever_shaped_404(env):
    r = env.get("/v1/opportunities/nope")
    assert r.status_code == 404 and r.json() == {"code": "ResourceNotFound",
                                                 "message": "opportunities nope was not found"}
    assert env.get("/v1/stages/nope").status_code == 404


# --- rate limit -------------------------------------------------------------------------------
def test_429_with_retry_after_when_bucket_empty_then_recovers():
    e = Env(rate=2.0, burst=3)
    assert [e.get("/v1/stages").status_code for _ in range(3)] == [200, 200, 200]
    r = e.get("/v1/stages")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert r.json()["code"] == "TooManyRequests"
    e.clock.t += 1.0  # 2 tokens refill
    assert e.get("/v1/stages").status_code == 200


def test_rate_limit_is_per_key():
    e = Env(rate=1.0, burst=1)
    e.client.app.state  # noqa: B018
    other = TestClient(create_app(e.store, [KEY, "k2"], rate=1.0, burst=1, clock=e.clock))
    k2 = {"Authorization": "Basic " + base64.b64encode(b"k2:").decode()}
    assert other.get("/v1/stages", headers=AUTH).status_code == 200
    assert other.get("/v1/stages", headers=AUTH).status_code == 429
    assert other.get("/v1/stages", headers=k2).status_code == 200


def test_unauthenticated_requests_do_not_drain_a_keys_bucket():
    e = Env(rate=1.0, burst=1)
    for _ in range(5):
        assert e.client.get("/v1/stages").status_code == 401
    assert e.get("/v1/stages").status_code == 200


# --- filters / views -----------------------------------------------------------------------------
def test_filters_stage_archived_and_expand(env):
    stage = env.get("/v1/stages").json()["data"][2]["id"]
    got = env.get("/v1/opportunities", stage_id=stage).json()["data"]
    assert got and all(o["stage"] == stage for o in got)
    arch = env.get("/v1/opportunities", archived="true").json()["data"]
    assert arch and all(o["archived"]["archivedAt"] for o in arch)
    act = env.get("/v1/opportunities", archived="false").json()["data"]
    assert len(arch) + len(act) == len(ALL_IDS)
    assert env.get("/v1/opportunities", archived="maybe").status_code == 400
    exp = env.get("/v1/opportunities", expand="stage,contact", limit=1).json()["data"][0]
    assert exp["stage"]["text"] and exp["contact"]["emails"]


def test_confidential_hidden_by_default(env):
    assert len(env.get("/v1/opportunities", confidentiality="all").json()["data"]) == len(ALL_IDS) + 1
    assert env.get("/v1/opportunities", confidentiality="bogus").status_code == 400


def test_contact_and_stage_endpoints(env):
    opp = env.get("/v1/opportunities", limit=1).json()["data"][0]
    assert env.get("/v1/contacts/" + opp["contact"]).json()["data"]["id"] == opp["contact"]
    assert env.get("/v1/stages/" + opp["stage"]).json()["data"]["id"] == opp["stage"]


# --- notes / mutations / incremental sync ----------------------------------------------------
def test_notes_list_and_post(env):
    oid = next(o for o in ALL_IDS)
    before = env.get(f"/v1/opportunities/{oid}/notes").json()
    assert before["hasNext"] is False
    r = env.client.post(f"/v1/opportunities/{oid}/notes", json={"value": "hello", "score": 3}, headers=AUTH)
    assert r.status_code == 201 and "noteId" in r.json()["data"]
    after = env.get(f"/v1/opportunities/{oid}/notes").json()["data"]
    assert len(after) == len(before["data"]) + 1 and after[0]["text"] == "hello"


@pytest.mark.parametrize("body", [{}, {"value": ""}, {"value": "x", "score": 9}, {"value": "x", "secret": "y"}])
def test_bad_note_bodies_are_400(env, body):
    assert env.client.post(f"/v1/opportunities/{ALL_IDS[0]}/notes", json=body, headers=AUTH).status_code == 400


def test_mutation_appears_in_updated_at_start_query(env):
    oid = ALL_IDS[5]
    mark = env.clock.ms() + 1
    env.clock.t += 10
    assert env.get("/v1/opportunities", updated_at_start=mark).json()["data"] == []
    env.client.post(f"/v1/opportunities/{oid}/notes", json={"value": "n"}, headers=AUTH)
    got = env.get("/v1/opportunities", updated_at_start=mark).json()["data"]
    assert [o["id"] for o in got] == [oid] and got[0]["updatedAt"] >= mark
    assert env.get("/v1/opportunities", updated_at_end=mark - 1).json()["data"]  # old records remain below the mark
    assert env.get("/v1/opportunities", updated_at_start="x").status_code == 400


def test_stage_change_archive_delete_bump_updated_at_and_fire_webhooks(env):
    h = env.client.post("/v1/webhooks", json={"url": "http://r.local/hook", "event": "candidateStageChange"},
                        headers=AUTH)
    assert h.status_code == 201
    token = h.json()["data"]["data"]["configuration"]["signatureToken"]
    for ev in ("candidateArchiveChange", "candidateDeleted", "applicationCreated"):
        env.hooks.register("http://r.local/hook", ev, signature_token=token)
    stages = env.get("/v1/stages").json()["data"]
    opp = env.get("/v1/opportunities", limit=1, archived="false").json()["data"][0]
    old = opp["updatedAt"]
    env.clock.t += 5
    to = next(s["id"] for s in stages if s["id"] != opp["stage"])
    r = env.client.put(f"/v1/opportunities/{opp['id']}/stage", json={"stage": to}, headers=AUTH)
    assert r.status_code == 200 and r.json()["data"]["updatedAt"] > old
    reason = env.get("/v1/archive_reasons").json()["data"][1]["id"]
    env.clock.t += 1
    env.client.put(f"/v1/opportunities/{opp['id']}/archived", json={"reason": reason}, headers=AUTH)
    env.clock.t += 1
    created = env.client.post("/_local/opportunities", json={"name": "New Person", "emails": ["n@example.com"]},
                              headers=AUTH)
    assert created.status_code == 201
    env.clock.t += 1
    assert env.client.delete(f"/_local/opportunities/{opp['id']}", headers=AUTH).status_code == 204
    assert env.get("/v1/opportunities/" + opp["id"]).status_code == 404
    assert [d["id"] for d in env.get("/v1/opportunities/deleted").json()["data"]] == [opp["id"]]

    events = [b["event"] for _, b in env.sent]
    assert events == ["candidateStageChange", "candidateArchiveChange", "applicationCreated", "candidateDeleted"]
    stage_hook = env.sent[0][1]
    assert stage_hook["data"]["toStageId"] == to and stage_hook["data"]["fromStageId"] == opp["stage"]
    assert stage_hook["data"]["opportunityId"] == opp["id"] and len(stage_hook["token"]) == 48
    assert env.sent[1][1]["data"]["fromArchived"] is None and env.sent[1][1]["data"]["toArchived"]["reason"] == reason
    for _, body in env.sent:
        assert verify_signature(token, body)


def test_unarchive_and_hired_events(env):
    token = "tok"
    for ev in ("candidateArchiveChange", "candidateHired"):
        env.hooks.register("http://r.local/h", ev, signature_token=token)
    oid = ALL_IDS[0]
    hired = env.get("/v1/archive_reasons").json()["data"][0]["id"]
    env.client.put(f"/v1/opportunities/{oid}/archived", json={"reason": hired}, headers=AUTH)
    env.client.put(f"/v1/opportunities/{oid}/archived", json={"reason": None}, headers=AUTH)
    assert [b["event"] for _, b in env.sent] == ["candidateArchiveChange", "candidateHired", "candidateArchiveChange"]
    assert env.sent[2][1]["data"]["toArchived"] is None


# --- webhook signatures ------------------------------------------------------------------------
def test_signature_verifies_and_tampering_fails(env):
    env.hooks.register("http://r.local/h", "candidateStageChange", signature_token="secret-1")
    env.store.change_stage(ALL_IDS[0], env.store.stages[-1]["id"])
    body = env.sent[0][1]
    assert verify_signature("secret-1", body)
    assert not verify_signature("wrong-secret", body)
    assert not verify_signature("secret-1", {**body, "triggeredAt": body["triggeredAt"] + 1})
    assert not verify_signature("secret-1", {**body, "token": "x" * 48})
    assert not verify_signature("secret-1", {**body, "signature": "0" * 64})
    assert not verify_signature("secret-1", {"token": "a"})


def test_origin_condition_filters_events(env):
    env.hooks.register("http://r.local/h", "candidateStageChange", {"origins": ["referred"]}, "t")
    opps = env.store.opportunities
    ref = next(o for o in opps.values() if o["origin"] == "referred")
    other = next(o for o in opps.values() if o["origin"] == "applied")
    env.store.change_stage(other["id"], env.store.stages[-1]["id"] if other["stage"] != env.store.stages[-1]["id"] else env.store.stages[0]["id"])
    assert env.sent == []
    env.store.change_stage(ref["id"], env.store.stages[-1]["id"] if ref["stage"] != env.store.stages[-1]["id"] else env.store.stages[0]["id"])
    assert len(env.sent) == 1


def test_delivery_retries_then_records_failure():
    calls = []
    hooks = Webhooks(sender=lambda u, b: calls.append(1) or 500, synchronous=True, attempts=3, retry_delay=0)
    hooks.register("http://r.local/h", "candidateDeleted", signature_token="t")
    store = Store.from_file(FIXTURE, Clock().ms, hooks)
    store.delete_opportunity(ALL_IDS[0])
    assert len(calls) == 3 and hooks.history[0]["status"] == 500 and hooks.history[0]["attempts"] == 3


def test_webhook_registration_validation(env):
    for body in ({}, {"url": "ftp://x", "event": "candidateDeleted"}, {"url": "http://x", "event": "nope"}):
        assert env.client.post("/v1/webhooks", json=body, headers=AUTH).status_code == 400
    assert env.client.post("/v1/webhooks", content=b"not json", headers=AUTH).status_code == 400


# --- data file errors ------------------------------------------------------------------------------
def test_malformed_data_files_fail_loudly(tmp_path):
    hooks = Webhooks(synchronous=True)
    with pytest.raises(FixtureError, match="not found"):
        Store.from_file(tmp_path / "missing.json", Clock().ms, hooks)
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    with pytest.raises(FixtureError, match="not valid JSON"):
        Store.from_file(bad, Clock().ms, hooks)
    data = json.loads(FIXTURE.read_text())
    data["opportunities"][0]["stage"] = "no-such-stage"
    bad.write_text(json.dumps(data))
    with pytest.raises(FixtureError, match="unknown stage"):
        Store.from_file(bad, Clock().ms, hooks)
    bad.write_text("[]")
    with pytest.raises(FixtureError, match="JSON object"):
        Store.from_file(bad, Clock().ms, hooks)


def test_create_app_requires_a_key():
    with pytest.raises(ValueError):
        create_app(Env().store, [""])


def test_cli_exits_2_on_bad_data_file(tmp_path, capsys):
    from recruiting_context_layer.lever_compat.__main__ import main
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert main(["--data", str(bad), "--api-key", "k"]) == 2
    assert "not valid JSON" in capsys.readouterr().err
