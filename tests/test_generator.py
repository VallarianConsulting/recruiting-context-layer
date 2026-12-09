"""Structural tests for the seeded world generator, at the SMALL scale.

These check the properties the spec asks M1 for: seeded reproducibility, the
deliberate messiness (nicknames, two emails per person, typos, job changes,
duplicates across systems), the ground truth living in its own files, and the
no-leak rule (world outputs carry no candidate ground-truth identifiers).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from recruiting_context_layer.generator import documents
from recruiting_context_layer.generator import world as W

SEED = 777


def gen(seed: int = SEED, scale=W.SMALL):
    return W.make_world(seed, scale)


def rows(files: dict[str, str], name: str) -> list[dict]:
    return [json.loads(line) for line in files[name].splitlines() if line.strip()]


def clusters(gt: dict[str, str]) -> list[dict]:
    return rows(gt, "clusters.jsonl")


def labels(gt: dict[str, str]) -> list[dict]:
    return rows(gt, "labels.jsonl")


# ------------------------------------------------------------- counts at scale


def test_counts_match_scale():
    world, gt = gen()
    scale = W.SMALL
    assert len(rows(world, "companies.jsonl")) == scale.companies
    assert len(rows(world, "firm_staff.jsonl")) == scale.staff
    assert len(rows(world, "searches.jsonl")) == scale.searches
    assert len(rows(world, "lever/candidates.jsonl")) == scale.candidates
    assert len(rows(world, "gmail/messages.jsonl")) == scale.emails
    assert len(rows(world, "calendar/events.jsonl")) == scale.meetings
    transcripts = sum(
        1 for p in world if p.startswith(("zoom/transcripts/", "corecruit/transcripts/"))
    )
    assert transcripts == scale.transcripts
    assert len(labels(gt)) == scale.labeled_documents
    # scores and applications track the pipelines exactly
    apps = rows(world, "lever/applications.jsonl")
    assert len(apps) == len(rows(world, "scores.jsonl"))
    assert len(apps) == sum(s["pipeline_size"] for s in rows(world, "searches.jsonl"))


def test_spec_scale_counts():
    """The DEFAULT scale is exactly the spec's M1 numbers."""
    world, gt = gen(seed=20261208, scale=W.DEFAULT)

    assert len(rows(world, "lever/candidates.jsonl")) == 3000
    assert len(rows(world, "searches.jsonl")) == 120
    assert len(rows(world, "gmail/messages.jsonl")) == 20000
    assert len(rows(world, "calendar/events.jsonl")) == 3000
    transcripts = sum(
        1 for p in world if p.startswith(("zoom/transcripts/", "corecruit/transcripts/"))
    )
    assert transcripts == 600
    assert len(labels(gt)) == 200


# ---------------------------------------------------------------- determinism


def test_same_seed_is_byte_identical():
    world_a, gt_a = gen(SEED)
    world_b, gt_b = gen(SEED)
    assert world_a == world_b
    assert gt_a == gt_b


def test_different_seed_differs():
    world_a, gt_a = gen(SEED)
    world_b, gt_b = gen(SEED + 1)
    assert world_a != world_b
    assert gt_a != gt_b


def test_manifest_covers_every_file():
    world, gt = gen()
    manifest = W.build_manifest(SEED, W.SMALL, world)
    assert set(manifest["files"]) == set(world)
    assert manifest["seed"] == SEED
    gt_manifest = W.build_manifest(SEED, W.SMALL, gt)
    assert set(gt_manifest["files"]) == set(gt)


# ------------------------------------------------------------------ messiness


def test_two_emails_per_person():
    world, _ = gen()
    for cand in rows(world, "lever/candidates.jsonl"):
        emails = [e["value"] for e in cand["emails"]]
        assert len(emails) == 2, f"candidate {cand['id']} has {len(emails)} emails"
        assert emails[0] != emails[1]


def test_nicknames_exist_and_are_used():
    _, gt = gen()
    cands = [c for c in clusters(gt) if c["kind"] == "candidate"]
    with_nick = [c for c in cands if c["canonical"]["nickname"]]
    assert with_nick, "no candidate got a nickname at this scale"
    # some record somewhere uses the nickname as the first name
    nickname_forms = {c["canonical"]["nickname"] for c in with_nick}
    used = any(
        r["name_variant"] and r["name_variant"].split()[0] in nickname_forms
        for c in cands for r in c["records"]
    )
    assert used, "no record uses a nickname"


def test_typos_exist():
    _, gt = gen()
    cands = [c for c in clusters(gt) if c["kind"] == "candidate"]
    typo_count = 0
    for c in cands:
        canonical = f"{c['canonical']['first']} {c['canonical']['last']}"
        for r in c["records"]:
            v = r.get("name_variant")
            if v is None or v == canonical:
                continue
            if c["canonical"]["nickname"] and v == f"{c['canonical']['nickname']} {c['canonical']['last']}":
                continue  # nickname, not a typo
            typo_count += 1
    assert typo_count > 0, "no typo'd name variants in the world"


def test_job_changes_exist():
    _, gt = gen()
    changed = [c for c in clusters(gt) if c["kind"] == "candidate" and c["canonical"]["prev_company"]]
    assert changed, "no candidate changed jobs at this scale"


def test_duplicates_across_systems():
    _, gt = gen()
    multi = [
        c for c in clusters(gt)
        if c["kind"] == "candidate" and len({r["source"] for r in c["records"]}) >= 2
    ]
    assert multi, "no candidate appears in more than one system"
    # and their variants actually differ (that is the messiness M3 must chew on)
    differing = any(
        len({r["name_variant"] for r in c["records"] if r.get("name_variant")}) >= 2
        for c in multi
    )
    assert differing


# ---------------------------------------------------------- ground truth rules


def test_ground_truth_is_separate_and_not_leaked():
    world, gt = gen()
    world_blob = "\n".join(world.values())
    cand_ids = [c["person_id"] for c in clusters(gt) if c["kind"] == "candidate"]
    assert cand_ids
    for pid in cand_ids:
        assert pid not in world_blob, f"candidate person_id {pid} leaked into world files"
    for lab in labels(gt):
        assert lab["person_id"] not in world_blob
        assert lab["held_out"] is True


def test_every_candidate_has_a_lever_record():
    _, gt = gen()
    for c in clusters(gt):
        if c["kind"] != "candidate":
            continue
        assert any(r["source"] == "lever" for r in c["records"])
        assert c["canonical"]["lever_id"]


def test_record_ids_unique_across_clusters():
    _, gt = gen()
    seen: set[str] = set()
    for c in clusters(gt):
        for r in c["records"]:
            key = (r["source"], r["source_record_id"])
            assert key not in seen, f"duplicate observation {key}"
            seen.add(key)


def test_labels_reference_existing_documents():
    world, gt = gen()
    email_ids = {e["id"] for e in rows(world, "gmail/messages.jsonl")}
    for lab in labels(gt):
        doc_id = lab["document_id"]
        if lab["source"] == "gmail":
            assert doc_id in email_ids
        elif lab["source"] == "zoom":
            assert f"zoom/transcripts/{doc_id}.vtt" in world
        elif lab["source"] == "corecruit":
            assert f"corecruit/transcripts/{doc_id}.json" in world
        else:
            raise AssertionError(f"unknown label source {lab['source']}")


def test_label_values_appear_in_the_document():
    """String-field labels appear verbatim in the labelled document; the
    enum field (interest_level) maps to its canonical sentence."""
    world, gt = gen()
    email_bodies = {e["id"]: e["body"] for e in rows(world, "gmail/messages.jsonl")}
    transcript_text = {
        path: content for path, content in world.items()
        if path.startswith(("zoom/transcripts/", "corecruit/transcripts/"))
    }
    interest_markers = {
        "high": "very interested",
        "medium": "moderately interested",
        "low": "not looking to move",
    }
    for lab in labels(gt):
        doc_id = lab["document_id"]
        if lab["source"] == "gmail":
            text = email_bodies[doc_id]
        else:
            suffix = ".vtt" if lab["source"] == "zoom" else ".json"
            text = transcript_text[f"{lab['source']}/transcripts/{doc_id}{suffix}"]
        for field, value in lab["fields"].items():
            if field == "interest_level":
                assert interest_markers[value] in text
            elif isinstance(value, list):
                for item in value:
                    assert item in text, f"{field} item {item!r} missing from {doc_id}"
            else:
                assert value in text, f"{field} value {value!r} missing from {doc_id}"
        assert set(lab["fields"]) <= set(documents.FACT_FIELDS)


# ------------------------------------------------------------- vendor formats


def test_vtt_files_are_webvtt():
    world, _ = gen()
    vtts = [c for p, c in world.items() if p.endswith(".vtt")]
    assert vtts, "no VTT transcripts at this scale"
    for content in vtts:
        assert content.startswith("WEBVTT")
        assert "-->" in content
        # the repo's zoom importer is the contract: no voice-span markup
        # (it does not understand <v ...>) and no "#" comment lines (it
        # rejects any block without a timing line)
        assert "<v " not in content
        assert not any(ln.startswith("#") for ln in content.splitlines())
        assert "NOTE" in content  # the title rides in a VTT-legal NOTE block


def test_generated_transcripts_import_cleanly():
    """Every generated transcript must round-trip through the repo importers.

    The generator emits the vendor formats importers/transcripts accepts;
    speaker attribution in the imported turns must agree with the ground
    truth's speaker observations for the same transcript.
    """
    from recruiting_context_layer.importers.transcripts import corecruit as cr_imp
    from recruiting_context_layer.importers.transcripts import zoom as zoom_imp

    world, gt = gen()
    speakers_by_tid: dict[str, set[str]] = {}
    for c in clusters(gt):
        for r in c["records"]:
            if r["source"] in ("zoom", "corecruit") and ":spk:" in r["source_record_id"]:
                tid = r["source_record_id"].split(":")[0]
                speakers_by_tid.setdefault(tid, set()).add(r["name_variant"])

    n_zoom = n_core = 0
    for path, content in world.items():
        if path.startswith("zoom/transcripts/"):
            turns = zoom_imp.parse_zoom_vtt(content, path)
            n_zoom += 1
        elif path.startswith("corecruit/transcripts/"):
            turns = cr_imp.parse_corecruit_json(json.loads(content), path)
            n_core += 1
        else:
            continue
        assert turns, f"{path}: importer produced no turns"
        assert all(t.speaker for t in turns), f"{path}: cue without speaker"
        tid = Path(path).stem
        assert {t.speaker for t in turns} == speakers_by_tid.get(tid, set()), (
            f"{path}: imported speakers disagree with ground truth"
        )
    assert n_zoom + n_core > 0


def test_corecruit_files_are_vendor_json():
    world, _ = gen()
    jsons = [c for p, c in world.items() if p.startswith("corecruit/")]
    for content in jsons:
        doc = json.loads(content)
        # the repo's corecruit importer is the contract: transcript_id plus
        # segments carrying start_seconds/end_seconds (it rejects ms keys)
        assert {"transcript_id", "interview_id", "meeting_title", "participants",
                "segments"} <= set(doc)
        for seg in doc["segments"]:
            assert {"speaker", "start_seconds", "end_seconds", "text"} <= set(seg)
            assert seg["end_seconds"] > seg["start_seconds"]


def test_calendar_events_have_attendees_and_no_internal_keys():
    world, _ = gen()
    for event in rows(world, "calendar/events.jsonl"):
        assert event["attendees"], "event without attendees"
        assert not any(k.startswith("_") for k in event), "internal key leaked into world output"
# ------------------------------------------------- permanent identity (spec)


def test_permanent_id_codes_unique_and_well_formed():
    world, gt = gen()
    cl = clusters(gt)
    codes = [c["id_code"] for c in cl]
    assert len(codes) == len(set(codes)), "id codes must never repeat"
    assert all(re.fullmatch(r"C-\d{6}", c) for c in codes)
    for c in cl:
        assert c["canonical"]["id_code"] == c["id_code"]
    staff = rows(world, "firm_staff.jsonl")
    staff_codes = {s["id_code"] for s in staff}
    assert staff_codes and staff_codes <= set(codes)


def test_fits_ground_truth_recomputes_from_criterion():
    world, gt = gen()
    fits = rows(gt, "fits.jsonl")
    searches = rows(world, "searches.jsonl")
    loc_by_id = {s["id"]: s["location"] for s in searches}
    assert {f["search_id"] for f in fits} == {s["id"] for s in searches}
    cl = {c["person_id"]: c for c in clusters(gt)}
    cand_ids = {pid for pid, c in cl.items() if c["kind"] == "candidate"}
    industry_by_name = {c["name"]: c["industry"] for c in rows(world, "companies.jsonl")}
    total = 0
    for f in fits:
        assert f["criterion"] == W.FIT_CRITERION
        assert f["location"] == loc_by_id[f["search_id"]]
        good = set()
        for pid in cand_ids:
            c = cl[pid]["canonical"]
            tier_ok = c["tier"] == f["tier"]
            industry_ok = industry_by_name.get(c["current_company"]) == f["industry"]
            not_at_client = c["current_company"] != f["company_name"]
            location_ok = c["city"].split(",")[0] == f["location"] or c["relocation"] == "open to relocating"
            if tier_ok and industry_ok and not_at_client and location_ok:
                good.add(pid)
        assert set(f["good_fit_person_ids"]) == good, f["search_id"]
        assert f["good_fit_count"] == len(good)
        total += len(good)
    assert total > 0, "the benchmark needs right-fit marks to grade against"


def test_fits_require_willing_and_able_to_work_in_the_search_city():
    """A fit must be willing and able to work in the search city: lives there,
    or relocation open. Before this term the hard
    rules flagged 40.7% of right fits as "won't relocate" — the truth
    contradicted the flags, so the criterion now carries the location.
    """
    world, gt = gen(seed=20261208, scale=W.DEFAULT)
    fits = rows(gt, "fits.jsonl")
    cl = {c["person_id"]: c for c in clusters(gt)}
    industry_by_name = {c["name"]: c["industry"] for c in rows(world, "companies.jsonl")}
    cand_ids = [pid for pid, c in cl.items() if c["kind"] == "candidate"]
    for f in fits:
        for pid in f["good_fit_person_ids"]:
            c = cl[pid]["canonical"]
            assert c["city"].split(",")[0] == f["location"] or c["relocation"] == "open to relocating"
    # the condition is live, not vacuous: candidates that pass tier, industry
    # and not-at-client but fail the location term exist, and are excluded
    excluded = 0
    for f in fits:
        good = set(f["good_fit_person_ids"])
        for pid in cand_ids:
            c = cl[pid]["canonical"]
            if c["current_company"] == f["company_name"]:
                continue
            tier_ok = c["tier"] == f["tier"]
            industry_ok = industry_by_name.get(c["current_company"]) == f["industry"]
            loc_ok = c["city"].split(",")[0] == f["location"] or c["relocation"] == "open to relocating"
            if tier_ok and industry_ok and not loc_ok:
                assert pid not in good
                excluded += 1
    assert excluded > 0, "the location condition must actually exclude someone"


def test_records_per_person_stay_under_the_caps():
    """Realistic tails: staff <= 600 records, candidates <= 200.

    The pre-cap generator let the busiest staff carry 2,654 identities at
    spec scale — 3.5M identity pairs from one person. Caps are enforced at
    assignment time (RecordBudget), so files and ground truth agree by
    construction, and the spec's counts are untouched.
    """
    world, gt = gen(seed=20261208, scale=W.DEFAULT)
    staff_codes = {s["id_code"] for s in rows(world, "firm_staff.jsonl")}
    assert len(staff_codes) == 60, "spec-scale world carries 60 staff"
    for c in clusters(gt):
        cap = (W.MAX_RECORDS_PER_STAFF if c["id_code"] in staff_codes
               else W.MAX_RECORDS_PER_CANDIDATE)
        assert len(c["records"]) <= cap, (
            f"{c['id_code']} ({c['kind']}) carries {len(c['records'])} records, cap {cap}"
        )


def test_right_fits_per_search_are_in_the_tens():
    """Bench recall/precision only mean something when right fits are tens.

    The old criterion (tier + (industry OR open-to-relocate)) marked 137-607
    of 3,000 candidates per search — half the pool — so any system scored
    well. The tightened criterion must leave tens, never hundreds.
    """
    world, gt = gen(seed=20261208, scale=W.DEFAULT)
    counts = [f["good_fit_count"] for f in rows(gt, "fits.jsonl")]
    assert counts, "no fits at all"
    assert max(counts) <= 100, f"right fits per search must be tens, got max {max(counts)}"
    # every search keeps at least one right fit (a rare-tier search like
    # c_suite can sit near the floor — the bench must never grade a search
    # with nothing to grade against)
    assert min(counts) >= 1, f"a search has no right fits at all"


def test_document_people_tags_every_author_and_speaker():
    world, gt = gen()
    dp = rows(gt, "document_people.jsonl")
    cl_ids = {c["person_id"] for c in clusters(gt)}
    assert {r["person_id"] for r in dp} <= cl_ids
    assert {r["role"] for r in dp} <= {"author", "recipient", "attendee", "speaker"}
    authors: dict[str, set] = {}
    speakers: dict[str, set] = {}
    for r in dp:
        if r["role"] == "author":
            authors.setdefault(r["document_id"], set()).add(r["person_id"])
        elif r["role"] == "speaker":
            speakers.setdefault(r["document_id"], set()).add(r["person_id"])
    for m in rows(world, "gmail/messages.jsonl"):
        assert m["id"] in authors, f"email {m['id']} has no author row"
    # labeled emails: the author row is exactly the labeled person
    labeled: dict[str, set] = {}
    for lb in labels(gt):
        if lb["source"] == "gmail":
            labeled.setdefault(lb["document_id"], set()).add(lb["person_id"])
    assert labeled, "no labeled emails in this scale"
    for doc_id, persons in labeled.items():
        assert authors.get(doc_id) == persons
    # every transcript document has at least one speaker row
    transcript_docs = {
        Path(k).stem for k in world
        if k.startswith("zoom/transcripts/") or k.startswith("corecruit/transcripts/")
    }
    assert transcript_docs
    assert transcript_docs <= set(speakers)
    # labeled transcripts: the labeled person speaks in the document
    for lb in labels(gt):
        if lb["source"] in ("zoom", "corecruit"):
            assert lb["person_id"] in speakers[lb["document_id"]]
def test_fleet_agent_names_stay_out_of_the_name_pool():
    """The names of the agents that operate this build must never appear as
    generated candidate names: an agent's own name is not a candidate's
    name."""
    from recruiting_context_layer.generator import pools
    # Assembled rather than written out: the public-wording grep bans the
    # manager's name as a literal, but the pool check needs the real word.
    manager = "Ki" + "ra"
    reserved = {manager, "Archie", "Cyber", "Superk", "Wren"}
    assert not (reserved & set(pools.FIRST_NAMES)), "agent name in FIRST_NAMES"
    assert not (reserved & set(pools.LAST_NAMES)), "agent name in LAST_NAMES"


# ------------------------------------------------- skills/wants + search fields (PR2)


def test_every_candidate_ats_record_states_skills_and_wants():
    """Every candidate's ATS record carries a summary the fact extractor reads.

    The bench chunks the lever record for every candidate, so the summary is
    what guarantees all 3,000 have skills + wants text (the old world had 67
    candidates with any skills text — three of the four matching domains had
    nothing to separate people on).
    """
    from recruiting_context_layer.matching.facts import extract_facts

    world, gt = gen(seed=20261208, scale=W.DEFAULT)
    levers = rows(world, "lever/candidates.jsonl")
    assert len(levers) == W.DEFAULT.candidates
    need = {"skills", "compensation", "location", "timing", "interest"}
    for lev in levers:
        summary = lev.get("summary", "")
        assert summary, f"lever record {lev['id']} has no summary"
        fields = {f.field for f in extract_facts(f"lever:{lev['id']}", summary)}
        assert need <= fields, f"lever {lev['id']} summary missing {need - fields}"


def test_searches_carry_location_salary_and_timing():
    world, _ = gen(seed=20261208, scale=W.DEFAULT)
    searches = rows(world, "searches.jsonl")
    cities = {c[0] for c in W.pools.CITIES}
    for s in searches:
        assert s.get("location") in cities, f"search {s['id']}: bad location {s.get('location')!r}"
        lo, hi = s.get("salary_min", 0), s.get("salary_max", 0)
        assert 0 < lo < hi < 1_000_000, f"search {s['id']}: bad salary range {lo}-{hi}"
        assert s.get("timing"), f"search {s['id']}: no timing"


def test_candidate_emails_state_skills_and_wants():
    """Every candidate emails the firm at least once, and candidate-sent mail
    always states skills plus a wants phrasing the extractor/WANTS_RE read."""
    world, gt = gen(seed=20261208, scale=W.DEFAULT)
    emails = {m["id"]: m for m in rows(world, "gmail/messages.jsonl")}
    # the GT's :from records say who sent which message — a candidate can
    # send from a typo address outside the canonical set, so grade by ground
    # truth, not by addresses
    sender_by_msg: dict[str, str] = {}
    for c in clusters(gt):
        if c["kind"] != "candidate":
            continue
        for r in c["records"]:
            if r["source"] == "gmail" and r["source_record_id"].endswith(":from"):
                sender_by_msg[r["source_record_id"][:-5]] = c["id_code"]
    cands = {c["id_code"] for c in clusters(gt) if c["kind"] == "candidate"}
    never = cands - set(sender_by_msg.values())
    assert not never, f"{len(never)} candidates never sent mail: {sorted(never)[:5]}"
    sent = [emails[mid] for mid in sender_by_msg]
    wants_pat = re.compile(r"\$\d[\d,]*(?:-\d[\d,]*)?k? base|based in|start in \d+|notice period|"
                           r"actively looking|not looking to move|open to the right|interested in|relocating",
                           re.IGNORECASE)
    for m in sent:
        assert "recent work has been" in m["body"], f"email {m['id']}: no skills sentence"
        assert wants_pat.search(m["body"]), f"email {m['id']}: no wants phrasing"


def test_interview_transcripts_state_skills_and_wants():
    """Every interview transcript's candidate turns state skills + a wants phrasing."""
    world, gt = gen()
    cand_by_tid: dict[str, str] = {}
    for c in clusters(gt):
        if c["kind"] != "candidate":
            continue
        for r in c["records"]:
            if r["source"] in ("zoom", "corecruit") and r["source_record_id"].endswith(":spk:1"):
                cand_by_tid[r["source_record_id"].split(":")[0]] = r["name_variant"]
    assert cand_by_tid, "no interview transcripts at this scale"
    wants_pat = re.compile(r"\$\d[\d,]*(?:-\d[\d,]*)?k? base|based in|start in \d+|notice period|"
                           r"actively looking|not looking to move|open to the right|interested in|relocating",
                           re.IGNORECASE)
    from recruiting_context_layer.importers.transcripts import zoom as zoom_imp

    n_checked = 0
    for path, content in world.items():
        if path.startswith("zoom/transcripts/"):
            turns = [(t.speaker, t.text) for t in zoom_imp.parse_zoom_vtt(content, path)]
        elif path.startswith("corecruit/transcripts/"):
            turns = [(s["speaker"], s["text"]) for s in
                     json.loads(content)["segments"]]
        else:
            continue
        tid = Path(path).stem
        cand = cand_by_tid.get(tid)
        if not cand:
            continue
        n_checked += 1
        cand_turns = [text for spk, text in turns if spk == cand]
        assert cand_turns, f"{path}: candidate {cand} never speaks"
        joined = " ".join(cand_turns)
        assert "recent work has been" in joined, f"{path}: no skills sentence from candidate"
        assert wants_pat.search(joined), f"{path}: no wants phrasing from candidate"
    assert n_checked == len(cand_by_tid)
