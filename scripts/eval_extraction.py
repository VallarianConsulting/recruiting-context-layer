#!/usr/bin/env python3
"""Grade LLM extraction against the generator's held-out labels and write docs/eval/extraction-report.md.

    OPENROUTER_API_KEY=... python scripts/eval_extraction.py \
        --world world-output --ground-truth ground-truth [--limit 10] [--out docs/eval]

Every number in the report is computed here from the model's answers and the labels. Results are cached per
document in --cache so a re-run after a crash never pays twice; a spend cap aborts the run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recruiting_context_layer.chunking import chunk_email, chunk_transcript  # noqa: E402
from recruiting_context_layer.extraction import (  # noqa: E402
    FIELD_NAMES, ExtractionConfig, ExtractionError, Extractor, OpenRouterClient, Thread, ThreadChunk, Usage)
from recruiting_context_layer.extraction.extractor import SYSTEM_PROMPT  # noqa: E402
from recruiting_context_layer.extraction.grading import LABEL_TO_FIELD, grade_document  # noqa: E402

THRESHOLD_OK = 0.90


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


class Corpus:
    """World files plus the ground-truth author map. The author map plays the role of resolved identity
    (M3): it says who wrote each chunk, which is what the database provides in production."""

    def __init__(self, world: Path, gt: Path) -> None:
        self.world = world
        self.people: dict[tuple[str, str | None], tuple[str, str]] = {}  # (doc, name_variant|None) -> (pid, code)
        self.author: dict[str, tuple[str, str]] = {}
        for r in _jsonl(gt / "document_people.jsonl"):
            if r["role"] == "author":
                self.author[r["document_id"]] = (r["person_id"], r["id_code"])
            elif r["role"] == "speaker":
                self.people[(r["document_id"], r["name_variant"])] = (r["person_id"], r["id_code"])
        self.messages: dict[str, dict] = {}
        self.threads: dict[str, list[dict]] = defaultdict(list)
        for m in _jsonl(world / "gmail" / "messages.jsonl"):
            self.messages[m["id"]] = m
            self.threads[m["threadId"]].append(m)
        for ms in self.threads.values():
            ms.sort(key=lambda m: (m["date"], m["id"]))

    def thread_for(self, label: dict) -> tuple[Thread, dict[str, str]]:
        """Build the whole thread or call; returns the Thread and chunk_id -> true author person_id."""
        doc, subject_pid = label["document_id"], label["person_id"]
        chunks: list[ThreadChunk] = []
        true_author: dict[str, str] = {}
        if label["source"] == "gmail":
            for m in self.threads[self.messages[doc]["threadId"]]:
                pid, pcode = self.author[m["id"]]
                for c in chunk_email(m["body"], subject=m["subject"]):
                    cid = f"{m['id']}:{c.seq}"
                    chunks.append(ThreadChunk(cid, f"From: {m['from']['name']}\n{c.content}", pcode,
                                              pid == subject_pid, m["date"]))
                    true_author[cid] = pid
            subject_code = self.author[doc][1]
            assert self.author[doc][0] == subject_pid
        else:
            ext = "vtt" if label["source"] == "zoom" else "json"
            path = self.world / label["source"] / "transcripts" / f"{doc}.{ext}"
            if label["source"] == "zoom":
                # The generator writes WebVTT cues as "<v Speaker>text" under a "# Interview" title line,
                # which the strict importer does not accept; read speaker and text from the voice tags.
                turns = [SimpleNamespace(speaker=m.group(1), text=m.group(2))
                         for m in (re.match(r"<v ([^>]+)>(.*)", l) for l in path.read_text(encoding="utf-8").splitlines())
                         if m]
            else:
                # The generator writes start_ms/end_ms; the strict CoRecruit importer wants start_seconds.
                # Only speaker and text matter here, so read the segments directly.
                segs = json.loads(path.read_text(encoding="utf-8"))["segments"]
                turns = [SimpleNamespace(speaker=g["speaker"], text=g["text"])
                         for i, g in enumerate(segs)]
            content = json.dumps([{"turn_index": i, "speaker": t.speaker, "text": t.text} for i, t in enumerate(turns)])
            subject_code = None
            for c in chunk_transcript(content, source=label["source"], transcript_id=doc):
                pid, pcode = self.people.get((doc, c.speaker), (None, "unresolved"))
                cid = f"{doc}:{c.seq}"
                chunks.append(ThreadChunk(cid, c.content, pcode, pid == subject_pid, ""))
                true_author[cid] = pid or ""
                if pid == subject_pid:
                    subject_code = pcode
        return Thread(subject_code or "subject", tuple(chunks)), true_author


def run_case(label: dict, corpus: Corpus, extractor: Extractor) -> dict:
    thread, true_author = corpus.thread_for(label)
    rec = {"document_id": label["document_id"], "source": label["source"], "chunks": len(thread.chunks)}
    try:
        res = extractor.extract(thread)
    except ExtractionError as exc:
        rec.update(error=str(exc), usage=exc.usage.__dict__, attempts=exc.attempts, facts=[],
                   dropped_citations=[], foreign_final=0)
        return rec
    foreign_final = sum(1 for f in res.facts for c in f.citations if true_author.get(c) != label["person_id"])
    rec.update(error=None, usage=res.usage.__dict__, attempts=res.attempts, dropped_citations=res.dropped_citations,
               foreign_final=foreign_final,
               facts=[{"field": f.field, "value": f.value, "citations": list(f.citations), "confidence": f.confidence,
                       "evidence": f.evidence, "review_state": f.review_state,
                       "review_reasons": list(f.review_reasons)} for f in res.facts])
    return rec


def _fact_objs(rec: dict):
    from recruiting_context_layer.extraction import ExtractedFact
    return {f["field"]: ExtractedFact(f["field"], f["value"], tuple(f["citations"]), f["confidence"], f["evidence"],
                                      f["review_state"], tuple(f["review_reasons"])) for f in rec["facts"]}


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}%" if b else "n/a"


def build_report(labels: list[dict], recs: dict[str, dict], meta: dict) -> str:
    per_field: dict[str, list[bool]] = defaultdict(list)
    auto_field: dict[str, list[bool]] = defaultdict(list)
    queued_field: Counter = Counter()
    recalls: list[float] = []
    foreign_final = sum(r["foreign_final"] for r in recs.values())
    foreign_raw = sum(len(r["dropped_citations"]) for r in recs.values())
    failed = [r for r in recs.values() if r["error"]]
    extra = 0
    for lab in labels:
        rec = recs[lab["document_id"]]
        facts = _fact_objs(rec)
        graded = grade_document(lab["fields"], facts)
        for f, ok in graded.items():
            per_field[f].append(ok)
            fact = facts.get(LABEL_TO_FIELD[f])
            if fact is not None and fact.review_state == "queued":
                queued_field[f] += 1
            elif fact is not None:
                auto_field[f].append(ok)
        recalls.append(sum(graded.values()) / len(graded))
        extra += sum(1 for name in facts if name not in {LABEL_TO_FIELD[f] for f in lab["fields"]})
    usage = Usage()
    for r in recs.values():
        usage = usage + Usage(**r["usage"])
    calls = sum(r["attempts"] for r in recs.values())
    n = len(labels)

    out = [
        "# Extraction accuracy report", "",
        "Generated by `scripts/eval_extraction.py`. Every number below is computed from the model's answers and the "
        "generator's held-out labels; none is typed.", "",
        "## Run", "",
        f"- Command: `{meta['command']}`",
        f"- Commit: `{meta['sha']}`{' (working tree dirty)' if meta['dirty'] else ''}",
        f"- Generated at: {meta['when']}",
        f"- Model: `{meta['model']}`, temperature {meta['temperature']}, review threshold {meta['threshold']}",
        f"- Dataset: generator seed {meta['seed']}, {meta['docs_total']} held-out labelled documents "
        f"({meta['gmail']} email threads, {meta['transcripts']} transcripts); documents graded in this run: {n}",
        f"- System prompt sha256: `{meta['prompt_sha'][:16]}`", "",
        "## Accuracy per field", "",
        "A field is correct when the extracted value equals the label (compensation: low, high, USD, per year; "
        "notice period: whole weeks; lists: same set, ignoring a leading the, a or an). A field the model did not return counts as wrong. "
        f"A field below {int(THRESHOLD_OK * 100)}% is marked WEAK.", "",
        "| Field | Labelled | Correct | Accuracy | Status | Sent to review | Accuracy when auto-accepted |",
        "|---|---:|---:|---:|---|---:|---:|",
    ]
    order = [f for f in LABEL_TO_FIELD if f in per_field]
    for f in order:
        c, t = sum(per_field[f]), len(per_field[f])
        status = "ok" if t and c / t >= THRESHOLD_OK else "WEAK"
        a = auto_field[f]
        out.append(f"| {f} | {t} | {c} | {pct(c, t)} | {status} | {queued_field[f]} ({pct(queued_field[f], t)}) | "
                   f"{pct(sum(a), len(a))} ({len(a)}) |")
    tot_c = sum(sum(v) for v in per_field.values())
    tot_t = sum(len(v) for v in per_field.values())
    out += ["", f"All labelled facts: {tot_c} of {tot_t} correct ({pct(tot_c, tot_t)}).", "",
            "## Per-candidate fact recall", "",
            f"- Mean over {n} candidates (labelled facts recovered correctly / labelled facts): "
            f"{100 * sum(recalls) / max(n, 1):.1f}%",
            f"- Candidates with every labelled fact correct: {sum(1 for r in recalls if r == 1.0)} of {n} "
            f"({pct(sum(1 for r in recalls if r == 1.0), n)})",
            f"- Extra facts returned for fields that document is not labelled for: {extra} (not graded)", "",
            "## Facts attributed to the wrong person", "",
            f"- Facts in the final output citing a chunk the subject did not write: **{foreign_final}**",
            f"- Citations the model proposed to a chunk the subject did not write, removed by the attribution guard "
            f"before output: {foreign_raw}", "",
            "The author of each chunk comes from the generator's ground truth (the role identity resolution plays "
            "in the database). The first number is what ships; the second is how often the model alone would have "
            "blurred two people.", "",
            "## Spend", "",
            "| Documents | Model calls | Malformed or refused | Prompt tokens | Completion tokens | Cost (USD) | Cost per document |",
            "|---:|---:|---:|---:|---:|---:|---:|",
            f"| {n} | {calls} | {len(failed)} | {usage.prompt_tokens} | {usage.completion_tokens} | "
            f"{usage.cost_usd:.4f} | {usage.cost_usd / max(n, 1):.5f} |", ""]
    if failed:
        out += ["Documents with no usable answer (counted wrong on every labelled field):", ""]
        out += [f"- `{r['document_id']}`: {r['error']}" for r in failed[:20]]
        out.append("")
    if meta["runs"]:
        out += ["## Full-set evaluation runs", "",
                "Each full run against the held-out set is logged in `docs/eval/extraction-runs.jsonl`. "
                f"Runs so far: {len(meta['runs'])}.", "",
                "| Run | Commit | Prompt sha256 | Cost (USD) | Documents |", "|---:|---|---|---:|---:|"]
        out += [f"| {i + 1} | `{r['sha'][:10]}` | `{r['prompt_sha'][:12]}` | {r['cost']:.4f} | {r['docs']} |"
                for i, r in enumerate(meta["runs"])]
        out.append("")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--world", required=True, type=Path)
    ap.add_argument("--ground-truth", required=True, type=Path, dest="gt")
    ap.add_argument("--limit", type=int, default=None, help="grade only the first N labelled documents (dry run)")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "eval")
    ap.add_argument("--cache", type=Path, default=None, help="per-document result cache (JSONL); default beside --out")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-cost", type=float, default=5.0, help="abort when cumulative spend reaches this (USD)")
    ap.add_argument("--model", default=None)
    args = ap.parse_args(argv)

    cfg = ExtractionConfig.from_env()
    if args.model:
        cfg = ExtractionConfig(**{**cfg.__dict__, "model": args.model})
    labels = sorted(_jsonl(args.gt / "labels.jsonl"), key=lambda l: l["document_id"])
    docs_total = len(labels)
    if args.limit:
        labels = labels[: args.limit]
    corpus = Corpus(args.world, args.gt)
    cache_path = args.cache or (args.out / ".extraction-cache.jsonl")
    cache: dict[str, dict] = {}
    if cache_path.exists():
        for r in _jsonl(cache_path):
            cache[r["document_id"]] = r
    extractor = Extractor(OpenRouterClient(cfg), cfg)

    recs: dict[str, dict] = {}
    spent = sum(r["usage"]["cost_usd"] for r in cache.values())
    todo = [l for l in labels if l["document_id"] not in cache]
    for l in labels:
        if l["document_id"] in cache:
            recs[l["document_id"]] = cache[l["document_id"]]
    print(f"{len(recs)} cached, {len(todo)} to run, spent so far ${spent:.4f}", file=sys.stderr)
    args.out.mkdir(parents=True, exist_ok=True)
    stop = False
    with ThreadPoolExecutor(args.workers) as pool, cache_path.open("a", encoding="utf-8") as cf:
        futs = {}
        it = iter(todo)

        def submit_next() -> None:
            nonlocal stop
            if spent >= args.max_cost:
                stop = True
                return
            lab = next(it, None)
            if lab is not None:
                futs[pool.submit(run_case, lab, corpus, extractor)] = lab

        for _ in range(args.workers):
            submit_next()
        while futs:
            for fut in as_completed(list(futs)):
                lab = futs.pop(fut)
                rec = fut.result()
                recs[lab["document_id"]] = rec
                cf.write(json.dumps(rec, sort_keys=True) + "\n")
                cf.flush()
                spent += rec["usage"]["cost_usd"]
                submit_next()
                break
    if stop:
        print(f"spend cap ${args.max_cost} reached; stopped early", file=sys.stderr)
        return 3
    labels = [l for l in labels if l["document_id"] in recs]

    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()

    prompt_sha = hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()
    sha, dirty = git("rev-parse", "HEAD"), bool(git("status", "--porcelain", "--", "src", "scripts"))
    runs_path = args.out / "extraction-runs.jsonl"
    runs = _jsonl(runs_path) if runs_path.exists() else []
    manifest = json.loads((args.gt / "manifest.json").read_text())
    meta = {
        "command": "python scripts/eval_extraction.py " + " ".join(
            a for a in (argv if argv is not None else sys.argv[1:])),
        "sha": sha, "dirty": dirty, "when": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "model": cfg.model, "temperature": cfg.temperature, "threshold": cfg.review_threshold,
        "seed": manifest.get("seed", "unknown"), "docs_total": docs_total,
        "gmail": sum(1 for l in labels if l["source"] == "gmail"),
        "transcripts": sum(1 for l in labels if l["source"] != "gmail"),
        "prompt_sha": prompt_sha, "runs": runs,
    }
    if not args.limit:
        total = Usage()
        for r in recs.values():
            total = total + Usage(**r["usage"])
        entry = {"sha": sha, "prompt_sha": prompt_sha, "cost": total.cost_usd, "docs": len(recs), "when": meta["when"]}
        if not any(e["prompt_sha"] == prompt_sha for e in runs):  # a re-score from cache is not a new model run
            runs.append(entry)
            with runs_path.open("a") as f:
                f.write(json.dumps(entry, sort_keys=True) + "\n")
        meta["runs"] = runs
    report = build_report(labels, recs, meta)
    target = args.out / ("extraction-report.md" if not args.limit else "extraction-report.dryrun.md")
    target.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
