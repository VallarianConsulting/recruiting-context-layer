"""Command line: generate briefs and playbooks.

    python -m recruiting_context_layer.briefs.cli world-brief --world W --ground-truth G --out DIR [--people N]
    python -m recruiting_context_layer.briefs.cli world-playbook --world W --ground-truth G --out DIR [--search ID]
    python -m recruiting_context_layer.briefs.cli trigger --database-url URL [--hours N] [--force]
    python -m recruiting_context_layer.briefs.cli brief --database-url URL --person ID_OR_UUID

The model key is read from OPENROUTER_API_KEY and never printed. Every call is appended to --spend-log.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..extraction.client import OpenRouterClient
from ..extraction.config import ExtractionConfig
from ..extraction.extractor import Extractor
from .config import BriefConfig, SpendTracker
from .generate import build_candidate_brief
from .loaders import facts_from_result, world_bundle, world_thread
from .playbook import SearchView, build_playbook, match_view


def _client(cfg: BriefConfig) -> OpenRouterClient:
    return OpenRouterClient(ExtractionConfig(model=cfg.model, base_url=cfg.base_url,
                                             max_output_tokens=cfg.max_output_tokens))


def _clusters(gt: Path) -> dict[str, dict]:
    return {c["person_id"]: c for c in map(json.loads, (gt / "clusters.jsonl").read_text().splitlines()) if c["kind"] == "candidate"}


def _write(out: Path, name: str, doc) -> None:
    (out / f"{name}.md").write_text(doc.render_markdown(), encoding="utf-8")
    (out / f"{name}.json").write_text(json.dumps(doc.to_dict(), indent=2), encoding="utf-8")


def world_briefs(args, cfg: BriefConfig, spend: SpendTracker) -> int:
    from ..matching.world import load_world

    world = load_world(args.world, args.ground_truth)
    clusters = _clusters(Path(args.ground_truth))
    from ..matching.facts import extract_facts

    def richness(pid: str) -> int:    # people whose text states the most kinds of fact make the fuller briefs
        return len({f.field for cid, t in world.chunks[pid] for f in extract_facts(cid, t, world.industry_by_company)})

    ranked = sorted(world.chunks, key=lambda p: (-richness(p), -len(world.chunks[p]), p))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    client, extractor = _client(cfg), Extractor(_client(cfg), ExtractionConfig(model=cfg.model, base_url=cfg.base_url))
    done = 0
    for pid in ranked:
        if done >= args.people:
            break
        raw = world.chunks[pid]
        if len(raw) < 2 or pid not in clusters:
            continue
        code, name = clusters[pid]["id_code"], sorted(world.names[pid])[0]
        spend.check()
        result = extractor.extract(world_thread(pid, code, raw))
        spend.add(result.usage, f"extract {code}")
        bundle = world_bundle(pid, code, name, raw, facts_from_result(result))
        doc = build_candidate_brief(bundle, client, cfg, spend)
        _write(out, f"brief-{code}", doc)
        print(f"{code}: {len(doc.cited_ids())} sources cited, {len(doc.dropped)} lines dropped; {spend.summary()}")
        done += 1
    return 0


def world_playbook(args, cfg: BriefConfig, spend: SpendTracker) -> int:
    from ..matching.bench import build_profiles
    from ..matching.facts import extract_facts
    from ..matching.matcher import TwoTowerMatcher
    from ..matching.rerank import CrossEncoderReranker
    from ..matching.rules import SearchRequirements, StaticFactSource
    from ..matching.world import load_world
    from ..search.embedder import SentenceTransformerEmbedder

    world = load_world(args.world, args.ground_truth)
    clusters = _clusters(Path(args.ground_truth))
    sid = args.search or sorted(world.briefs)[0]
    sb = world.briefs[sid]
    profiles = build_profiles(world)
    matcher = TwoTowerMatcher(SentenceTransformerEmbedder(batch_size=16), CrossEncoderReranker(batch_size=16), mode="domains")
    matcher.index(profiles)
    facts = {p.person_id: p.facts for p in profiles}
    req = SearchRequirements()
    matches = matcher.match(sb, limit=cfg.top_candidates, requirements=req, fact_source=StaticFactSource(facts))
    views = [match_view(m, clusters[m.person_id]["id_code"]) for m in matches]
    search = SearchView(sid, sb.role_title, sb.company, sb.industry, sb.brief, sb.must_haves)
    doc = build_playbook(search, views, _client(cfg), cfg, spend)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    _write(out, f"playbook-{sid[:8]}", doc)
    print(f"playbook {sid}: {len(doc.dropped)} lines dropped; {spend.summary()}")
    return 0


def database(args, cfg: BriefConfig, spend: SpendTracker) -> int:
    import psycopg

    from .loaders import load_bundle
    from .store import save_brief
    from .trigger import run_trigger

    with psycopg.connect(args.database_url, autocommit=True) as conn:
        if args.cmd == "trigger":
            cfg = BriefConfig(**{**cfg.__dict__, "window_hours": args.hours or cfg.window_hours})
            for r in run_trigger(conn, datetime.now(timezone.utc), lambda: _client(cfg), cfg, force=args.force):
                print(f"{r.meeting.id_code} {r.meeting.occurred_at:%Y-%m-%d %H:%M} {r.status} {r.detail}")
        else:
            doc = build_candidate_brief(load_bundle(conn, args.person, cfg.max_chunks), _client(cfg), cfg, spend)
            save_brief(conn, doc, "manual")
            print(doc.render_markdown())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spend-log", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("world-brief", "world-playbook"):
        p = sub.add_parser(name)
        p.add_argument("--world", required=True)
        p.add_argument("--ground-truth", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--people", type=int, default=3)
        p.add_argument("--search", default=None)
    t = sub.add_parser("trigger")
    t.add_argument("--database-url", required=True)
    t.add_argument("--hours", type=float, default=None)
    t.add_argument("--force", action="store_true")
    b = sub.add_parser("brief")
    b.add_argument("--database-url", required=True)
    b.add_argument("--person", required=True)
    args = ap.parse_args(argv)
    cfg = BriefConfig.from_env()
    spend = SpendTracker(cap_usd=cfg.spend_cap_usd, log_path=Path(args.spend_log) if args.spend_log else None)
    fn = {"world-brief": world_briefs, "world-playbook": world_playbook}.get(args.cmd, database)
    return fn(args, cfg, spend)


if __name__ == "__main__":
    sys.exit(main())
