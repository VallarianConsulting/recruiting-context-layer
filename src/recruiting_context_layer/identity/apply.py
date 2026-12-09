"""Apply a resolution to Postgres — the M1 identity layer in action.

Every record gets an identities row mapped to a permanent person. Clusters
become people: the survivor keeps its ID, absorbed persons get a permanent
person_redirects row, splits mint a new ID, and every change is an audit_log
row. Middle-band pairs land in identity_review (the review queue) instead of
merging or separating. Redirects are never removed — an old ID never comes
back to life and IDs are never reused.
"""

from __future__ import annotations

_ID_CODE_RE = r"^C-[0-9]+$"


def _next_id_code(conn) -> str:
    # Codes of people deleted everywhere are kept in the deletion receipt (audit_log, action 'privacy.delete') so a
    # retired code is never handed out again.
    row = conn.execute(
        "select greatest("
        "  coalesce((select max((substring(id_code from 3))::bigint) from people where id_code ~ '^C-[0-9]+$'), 0),"
        "  coalesce((select max((substring(c from 3))::bigint) from audit_log a, "
        "            jsonb_array_elements_text(a.after->'retired_id_codes') c "
        "            where a.action = 'privacy.delete' and c ~ '^C-[0-9]+$'), 0))"
    ).fetchone()
    return f"C-{int(row[0]) + 1:06d}"


def _mint_person(conn, display_name: str) -> str:
    person_id = conn.execute(
        "insert into people (id_code, kind, display_name) "
        "values (%s, 'candidate', %s) returning id",
        (_next_id_code(conn), display_name),
    ).fetchone()[0]
    return str(person_id)


def _audit(conn, *, actor: str, action: str, entity_id, before=None, after=None) -> None:
    import json
    conn.execute(
        "insert into audit_log (actor, action, entity_type, entity_id, before, after) "
        "values (%s, %s, 'person', %s, %s, %s)",
        (actor, action, str(entity_id),
         json.dumps(before) if before is not None else None,
         json.dumps(after) if after is not None else None),
    )


def _existing_mapping(conn) -> dict[tuple[str, str], str | None]:
    rows = conn.execute(
        "select source, source_record_id, person_id from identities"
    ).fetchall()
    return {(r[0], r[1]): (str(r[2]) if r[2] else None) for r in rows}


def apply_resolution(conn, resolution, *, actor: str = "system") -> dict:
    """Write a resolution into people / identities / person_redirects /
    audit_log / identity_review. Returns a summary of what changed."""
    existing = _existing_mapping(conn)
    clusters = resolution.clusters()

    # record lookup by key
    by_key = {r.key: r for r in resolution.records}

    # Which existing persons does each cluster touch, and which clusters does
    # each existing person touch? (merge = cluster absorbs persons; split =
    # person's records span clusters)
    person_clusters: dict[str, set[int]] = {}
    cluster_persons: dict[int, dict[str, list]] = {}
    for cid, members in clusters.items():
        for r in members:
            pid = existing.get(r.key)
            if pid:
                person_clusters.setdefault(pid, set()).add(cid)
                cluster_persons.setdefault(cid, {}).setdefault(pid, []).append(r)

    # splits first: a person whose records span clusters keeps the largest
    # cluster; the others get a freshly minted person (a split mints a new ID)
    splits: list[dict] = []
    for pid, cids in sorted(person_clusters.items()):
        if len(cids) < 2:
            continue
        sizes = {cid: len(cluster_persons[cid].get(pid, [])) for cid in cids}
        keeper = max(sorted(cids), key=lambda c: sizes[c])
        for cid in cids:
            if cid == keeper:
                continue
            new_pid = _mint_person(conn, f"split-of-{pid[:8]}")
            for r in cluster_persons[cid].get(pid, []):
                conn.execute(
                    "insert into identities (person_id, source, source_record_id, kind, "
                    "display_name, email, occurred_at) "
                    "values (%s, %s, %s, %s, %s, %s, %s) "
                    "on conflict (source, source_record_id) do update set "
                    "person_id = excluded.person_id, updated_at = now()",
                    (new_pid, r.source, r.source_record_id, r.kind, r.display_name,
                     r.emails[0] if r.emails else None, r.occurred_at),
                )
            splits.append({"old_person_id": pid, "new_person_id": new_pid, "cluster": cid})
            _audit(conn, actor=actor, action="person.split", entity_id=new_pid,
                   before={"person_id": pid, "cluster": cid},
                   after={"person_id": new_pid, "cluster": cid})
            for r in cluster_persons[cid].get(pid, []):
                existing[r.key] = new_pid

    # merges + person assignment: one person per cluster
    people_created = 0
    merges: list[dict] = []
    for cid in sorted(clusters):
        members = clusters[cid]
        # survivor: an existing person already on a member (earliest record
        # wins, ties by record key), else mint
        survivor = None
        for r in sorted(members, key=lambda r: (r.occurred_at or "", r.key)):
            pid = existing.get(r.key)
            if pid:
                survivor = pid
                break
        if survivor is None:
            display = next((r.display_name for r in members if r.display_name), "unknown")
            survivor = _mint_person(conn, display)
            people_created += 1
            _audit(conn, actor=actor, action="person.created", entity_id=survivor,
                   after={"id_code": _id_code_of(conn, survivor), "cluster": cid})

        for r in sorted(members, key=lambda r: r.key):
            pid = existing.get(r.key)
            if pid and pid != survivor:
                # absorbed person: permanent redirect + audit
                conn.execute(
                    "insert into person_redirects (old_person_id, new_person_id) "
                    "values (%s, %s) on conflict (old_person_id) do nothing",
                    (pid, survivor),
                )
                # chunks about the absorbed person re-tag onto the survivor:
                # substitute the id and dedupe (a chunk tagged with both
                # collapses to one survivor entry). Splits cannot be re-tagged
                # this way — which half a chunk belongs to needs identity
                # re-resolution — that is a named follow-up, not a guess.
                conn.execute(
                    "update chunks set person_ids = ("
                    "  select array_agg(distinct case when u.p = %s then %s "
                    "                                else u.p end)"
                    "  from unnest(person_ids) as u(p))"
                    " where %s = any(person_ids)",
                    (pid, survivor, pid),
                )
                merges.append({"absorbed_person_id": pid, "survivor_id": survivor,
                               "cluster": cid})
                _audit(conn, actor=actor, action="person.merge", entity_id=survivor,
                       before={"absorbed_person_id": pid},
                       after={"survivor_id": survivor, "cluster": cid})
            conn.execute(
                "insert into identities (person_id, source, source_record_id, kind, "
                "display_name, email, occurred_at) "
                "values (%s, %s, %s, %s, %s, %s, %s) "
                "on conflict (source, source_record_id) do update set "
                "person_id = excluded.person_id, updated_at = now()",
                (survivor, r.source, r.source_record_id, r.kind, r.display_name,
                 r.emails[0] if r.emails else None, r.occurred_at),
            )
            existing[r.key] = survivor

    # middle band -> the review queue (never removed silently; recruiters
    # approve or reject, and every decision is audited)
    queued = 0
    for pair, score in resolution.review_pairs:
        (sa, ra), (sb, rb) = sorted(pair)
        cur = conn.execute(
            "insert into identity_review "
            "(record_a_source, record_a_id, record_b_source, record_b_id, score) "
            "values (%s, %s, %s, %s, %s) on conflict do nothing",
            (sa, ra, sb, rb, score),
        )
        if cur.rowcount:
            queued += 1

    return {
        "clusters": len(clusters),
        "people_created": people_created,
        "merges": merges,
        "splits": splits,
        "review_queued": queued,
    }


def _id_code_of(conn, person_id) -> str | None:
    row = conn.execute("select id_code from people where id = %s", (person_id,)).fetchone()
    return row[0] if row else None


def decide_review_item(conn, review_id: str, *, approved: bool, actor: str) -> None:
    """Approve or reject one review-queue item; every decision is audited."""
    row = conn.execute(
        "select state from identity_review where id = %s", (review_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"no identity_review row {review_id}")
    if row[0] != "queued":
        raise ValueError(f"review item {review_id} is {row[0]}, not queued")
    conn.execute(
        "update identity_review set state = %s, reviewed_at = now(), reviewed_by = %s "
        "where id = %s",
        ("approved" if approved else "rejected", actor, review_id),
    )
    _audit(conn, actor=actor,
           action="identity_review.approved" if approved else "identity_review.rejected",
           entity_id=review_id, before={"state": "queued"},
           after={"state": "approved" if approved else "rejected"})