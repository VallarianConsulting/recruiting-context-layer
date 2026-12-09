"""Load a generated world into matcher inputs: dataset for the harness, profiles' raw material, search briefs.

Identity: the generator's resolved clusters stand in for the identity-resolution step (they say which
source records belong to one person). Nothing else is read from the ground-truth directory except the
right-fit marks, which are used only to grade. Candidate attributes (title, employer, relocation) come
from the world's text (emails, transcripts, the ATS record) through ``facts.extract_facts``, never from
the clusters' canonical block.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from recruiting_context_layer.importers.transcripts import zoom as _zoom_imp

from ..bench.interfaces import Dataset, Person, SearchSpec
from .facts import TIER_LABEL, dedupe_facts, extract_facts, seniority_tier
from .profile import SearchBrief
from .rules import SearchRequirements


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@dataclass
class World:
    dataset: Dataset
    briefs: dict[str, SearchBrief]
    chunks: dict[str, list[tuple[str, str]]]        # person_id -> [(chunk_id, raw text)]
    names: dict[str, set[str]]                      # person_id -> name variants (to strip)
    employer: dict[str, str]                        # person_id -> ATS current employer
    industry_by_company: dict[str, str]
    staff_names: set[str]
    right_fits: dict[str, set[str]]                 # search_id -> person ids (grading only)
    person_facts: dict[str, set[str]] = field(default_factory=dict)
    requirements: dict[str, SearchRequirements] = field(default_factory=dict)  # search_id -> hard-rule requirements
    facts: dict[str, list] = field(default_factory=dict)                       # person_id -> extracted Fact rows


class WorldGroundTruth:
    """GroundTruth protocol over the generator's fits file (the bench harness only grades with it)."""

    def __init__(self, world: World):
        self._w = world

    def search_ids(self) -> list[str]:
        return [s.search_id for s in self._w.dataset.searches]

    def right_fit_ids(self, search_id: str) -> set[str]:
        return set(self._w.right_fits[search_id])

    def person_facts(self, person_id: str) -> set[str]:
        return set()

    def all_person_ids(self) -> set[str]:
        return {p.person_id for p in self._w.dataset.people}


def _vtt_turns(text: str) -> list[tuple[str, str]]:
    """Zoom VTT turns via the repo's own importer — one format contract.

    merge=False keeps the turn list identical to the raw cue order the bench
    always consumed.
    """
    turns = _zoom_imp.parse_zoom_vtt(text, "transcript.vtt", merge=False)
    return [(t.speaker or "", t.text) for t in turns]


def load_world(world_dir: str | Path, gt_dir: str | Path, dataset_id: str = "world") -> World:
    w, g = Path(world_dir), Path(gt_dir)
    companies = _jsonl(w / "companies.jsonl")
    industry = {c["name"]: c["industry"] for c in companies}
    staff = {s["name"] for s in _jsonl(w / "firm_staff.jsonl")}
    levers = {c["id"]: c for c in _jsonl(w / "lever" / "candidates.jsonl")}

    pid_by_lever: dict[str, str] = {}
    pid_by_message: dict[str, str] = {}
    speaker: dict[str, tuple[str, str]] = {}      # transcript id -> (candidate person id, candidate name variant)
    recruiter_name: dict[str, str] = {}
    names: dict[str, set[str]] = {}
    for c in _jsonl(g / "clusters.jsonl"):
        if c["kind"] != "candidate":
            continue
        pid = c["person_id"]
        names[pid] = set()
        for r in c["records"]:
            sid = r["source_record_id"]
            if r.get("name_variant"):
                names[pid].add(r["name_variant"])
            if r["source"] == "lever":
                pid_by_lever[sid] = pid
            elif r["source"] == "gmail" and sid.endswith(":from"):
                pid_by_message[sid[:-5]] = pid
            elif r["source"] in ("zoom", "corecruit") and ":spk:" in sid:
                tid, idx = sid.split(":spk:")
                if idx == "1":
                    speaker[tid] = (pid, r["name_variant"])
                else:
                    recruiter_name[tid] = r["name_variant"]
    for lever_id, cand in levers.items():
        if lever_id in pid_by_lever:
            names[pid_by_lever[lever_id]].add(cand["name"])

    chunks: dict[str, list[tuple[str, str]]] = {pid: [] for pid in names}
    employer: dict[str, str] = {}
    requirements: dict[str, SearchRequirements] = {}
    ats: dict[str, list[str]] = {pid: [] for pid in names}
    mail: dict[str, list[str]] = {pid: [] for pid in names}
    for lever_id, pid in sorted(pid_by_lever.items()):
        company = levers[lever_id].get("company") or ""
        if company:
            employer[pid] = company
            chunks[pid].append((f"lever:{lever_id}", f"Current employer: {company}."))
            ats[pid].append(f"Current employer: {company}.")
    for a in _jsonl(w / "lever" / "applications.jsonl"):
        pid = pid_by_lever.get(a["candidate_id"])
        if pid:
            ats[pid].append(f"Applied: {a['name']} at {a['company']}.")
    for m in _jsonl(w / "gmail" / "messages.jsonl"):
        pid = pid_by_message.get(m["id"])
        if pid:
            text = f"Subject: {m['subject']}\n\n{m['body']}"
            chunks[pid].append((f"gmail:{m['id']}", text))
            mail[pid].append(text)
    for source in ("zoom", "corecruit"):
        for f in sorted((w / source / "transcripts").iterdir()):
            tid = f.stem
            if tid not in speaker:
                continue
            pid, who = speaker[tid]
            if f.suffix == ".vtt":
                turns = _vtt_turns(f.read_text(encoding="utf-8"))
            else:
                turns = [(s["speaker"], s["text"]) for s in json.loads(f.read_text(encoding="utf-8"))["segments"]]
            for i, (spk, text) in enumerate(turns):
                if spk == who and text:
                    chunks[pid].append((f"{source}:{tid}:{i}", text))
                    mail[pid].append(text)

    facts: dict[str, list] = {}
    for pid, chunk_list in chunks.items():
        rows: list = []
        for cid, text in chunk_list:
            rows += extract_facts(cid, text, industry, employer.get(pid))
        facts[pid] = dedupe_facts(rows)

    people = tuple(Person(pid, sorted(names[pid])[0] if names[pid] else pid, " ".join(ats[pid]), "\n".join(mail[pid]))
                   for pid in sorted(names))

    searches, briefs = [], {}
    for s in sorted(_jsonl(w / "searches.jsonl"), key=lambda r: r["id"]):
        ind = industry.get(s["company_name"], "")
        query = f"{s['role']} at {s['company_name']}" + (f" ({ind})" if ind else "")
        searches.append(SearchSpec(s["id"], query))
        tier = seniority_tier(s["role"])
        label = TIER_LABEL.get(tier or "", "")
        must = ([f"seniority: {label}"] if label else []) + (
            [f"industry experience in {ind} or open to relocating"] if ind else [])
        salary_lo, salary_hi = s.get("salary_min"), s.get("salary_max")
        pay = f"${salary_lo // 1000}-{salary_hi // 1000}k base" if salary_lo and salary_hi else ""
        requirements[s["id"]] = SearchRequirements(location=s.get("location") or None, salary_min=salary_lo, salary_max=salary_hi)
        briefs[s["id"]] = SearchBrief(s["id"], s["role"], s["company_name"], ind, label,
                                      f"{s['role']} for {s['company_name']}, a {ind} company.", tuple(must),
                                      location=s.get("location", ""), pay=pay, timing=s.get("timing", ""))
    fits = {r["search_id"]: set(r["good_fit_person_ids"]) for r in _jsonl(g / "fits.jsonl")}
    return World(Dataset(dataset_id, people, tuple(searches)), briefs, chunks, names, employer, industry,
                 staff, fits, requirements=requirements, facts=facts)
