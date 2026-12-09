"""Stage 3: structured extraction for (person, thread) pairs that are new or whose thread changed."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..extraction import ExtractionConfig, ExtractionError, Extractor
from ..extraction.store import load_thread, save_result
from .common import CANDIDATE_SQL, StageResult, rows, save_signature, stored_signatures

STAGE = "extract"

# (person, thread) pairs where the person wrote at least one chunk of the thread: a transcript turn they spoke
# (one resolved speaker), or an email they sent (the participant keyed "<message id>:from").
_AUTHORED = """
select distinct a.person_id::text, a.thread_id from (
  select c.person_ids[1] as person_id, c.thread_id
    from chunks c where c.speaker is not null and c.resolved and cardinality(c.person_ids) = 1
  union
  select ix.person_id, c.thread_id
    from chunks c
    join documents d on d.id = c.document_id
    join interactions i on i.id = d.interaction_id and i.kind = 'email'
    cross join lateral jsonb_array_elements(i.participants) pt
    join identities ix on ix.source = pt->>'source' and ix.source_record_id = pt->>'source_record_id'
   where c.speaker is null and ix.person_id is not null and (pt->>'source_record_id') like '%:from'
) a
join people p on p.id = a.person_id
where a.thread_id is not null and ({candidate})
order by 2, 1
"""

_THREAD_SIG = (
    "select coalesce(md5(string_agg(c.id::text || ':' || md5(c.content) || ':' || c.person_ids::text || ':' || c.resolved::text, ',' "
    "order by c.occurred_at, c.document_id, c.seq)), '') from chunks c where c.thread_id = %s")

_TOUCHED = ("select 1 from chunks c join pipeline_state s on s.stage = 'chunk' and s.key = c.document_id::text "
            "where c.thread_id = %s and s.updated_at >= %s limit 1")


def extract_changed_threads(conn: Any, llm: Callable[[], Any], *, config: ExtractionConfig | None = None,
                            candidate_sql: str = CANDIDATE_SQL, since: datetime | None = None,
                            limit: int | None = None) -> StageResult:
    """Run the extractor on every (candidate, thread) whose chunks changed since it was last extracted.

    ``llm`` is a getter for the model client (built only when a thread needs the model). The signature covers the
    thread's chunk ids, text, people and the model name, so a changed model re-extracts and an identical re-run
    does nothing. A thread whose model answer is refused is marked failed and left alone until its chunks change;
    a transient error (network, key) is reported and retried on the next run.
    """
    cfg = config or ExtractionConfig()
    result = StageResult(STAGE)
    done = stored_signatures(conn, STAGE)
    pairs = rows(conn, _AUTHORED.format(candidate=candidate_sql))
    result.details["threads_seen"] = len(pairs)
    sig_cache: dict[str, str] = {}
    pending = []
    for pid, thread in pairs:
        if thread not in sig_cache:
            sig_cache[thread] = rows(conn, _THREAD_SIG, (thread,))[0][0]
        sig = hashlib.sha256(f"{sig_cache[thread]}|{cfg.model}".encode()).hexdigest()
        if done.get(f"{pid}|{thread}", (None, ""))[0] == sig:
            continue
        if since is not None and not rows(conn, _TOUCHED, (thread, since)):
            continue
        pending.append((pid, thread, sig))
    result.details["pending"] = len(pending)
    if not pending:
        result.skipped_reason = "every thread's extraction is current"
        return result
    extractor = Extractor(llm(), cfg)
    facts = failed = 0
    for pid, thread, sig in pending[:limit]:
        key = f"{pid}|{thread}"
        try:
            thread_obj, docs = load_thread(conn, pid, thread)
            res = extractor.extract(thread_obj)
        except ExtractionError as exc:
            with conn.transaction():
                save_signature(conn, STAGE, key, sig, status="failed", detail=str(exc)[:300])
            failed += 1
            result.errors.append(f"{key}: {exc}")
            continue
        except Exception as exc:   # transient: no signature is stored, the next run tries again
            result.errors.append(f"{key}: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        with conn.transaction():
            facts += save_result(conn, res, pid, docs)
            save_signature(conn, STAGE, key, sig)
        result.processed += 1
    result.details.update(facts_written=facts, failed=failed)
    return result
