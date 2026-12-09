"""Deterministic identity rules: exact identifier matches auto-merge.

The spec's deterministic rules — email, phone, LinkedIn URL — are exact
matches on normalised identifiers. Two records sharing any normalised
identifier are the same person, full stop; no scoring, no queue.
"""

from __future__ import annotations

from .nicknames import canonicalise_first_name
from .records import IdentityRecord, norm_email, norm_linkedin, norm_phone

# The Jaro-Winkler band Splink's name comparisons threshold on; the deterministic
# pass uses the same band so a name-only speaker and an identified record only
# pair on a typo distance a human would also accept.
SURNAME_SIMILARITY = 0.88


class UnionFind:
    def __init__(self, keys: list[tuple[str, str]]):
        self._parent = {k: k for k in keys}

    def find(self, key):
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[key] != root:  # path compression
            self._parent[key], key = root, self._parent[key]
        return root

    def union(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        # keep the lexicographically smaller root: stable cluster identities
        lo, hi = (ra, rb) if ra <= rb else (rb, ra)
        self._parent[hi] = lo
        return True

    def same(self, a, b) -> bool:
        return self.find(a) == self.find(b)

    def groups(self) -> dict[object, list]:
        out: dict[object, list] = {}
        for k in self._parent:
            out.setdefault(self.find(k), []).append(k)
        return out


def deterministic_pass(records: list[IdentityRecord]) -> tuple[UnionFind, list[frozenset]]:
    """Union records that share an exact normalised email, phone or LinkedIn.

    Returns the union-find over all record keys and the identifier groups
    that caused merges (for the audit trail).
    """
    keys = [r.key for r in records]
    uf = UnionFind(keys)
    merge_groups: list[frozenset] = []

    def index_by(values) -> dict[str, list]:
        idx: dict[str, list] = {}
        for key, val in values:
            if val:
                idx.setdefault(val, []).append(key)
        return idx

    for index in (
        index_by((r.key, e) for r in records for e in (norm_email(x) for x in r.emails)),
        index_by([(r.key, norm_phone(r.phone)) for r in records]),
        index_by([(r.key, norm_linkedin(r.linkedin_url)) for r in records]),
    ):
        for group in index.values():
            if len(group) < 2:
                continue
            first = group[0]
            merged = False
            for other in group[1:]:
                if uf.union(first, other):
                    merged = True
            # one audit entry per identifier group that caused merges —
            # appending per pair would be O(group_size^2) memory, and the
            # heaviest identifier groups run to thousands of records
            if merged:
                merge_groups.append(frozenset(group))

    return uf, merge_groups


def _jaro_winkler(a: str, b: str) -> float:
    """Jaro-Winkler similarity of two lowercased strings — the measure Splink's
    name comparisons threshold on, implemented here so the deterministic pass
    needs no probabilistic model. Deterministic by construction."""
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    window = max(la, lb) // 2 - 1
    if window < 0:
        window = 0
    a_hit = [False] * la
    b_hit = [False] * lb
    matches = 0
    for i, ch in enumerate(a):
        for j in range(max(0, i - window), min(i + window + 1, lb)):
            if not b_hit[j] and b[j] == ch:
                a_hit[i] = b_hit[j] = True
                matches += 1
                break
    if not matches:
        return 0.0
    k = transpositions = 0
    for i in range(la):
        if a_hit[i]:
            while not b_hit[k]:
                k += 1
            if a[i] != b[k]:
                transpositions += 1
            k += 1
    transpositions //= 2
    jaro = (matches / la + matches / lb + (matches - transpositions) / matches) / 3
    prefix = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        prefix += 1
    return jaro + prefix * 0.1 * (1 - jaro)


def name_variant_pass(records: list[IdentityRecord], uf: UnionFind) -> list[frozenset]:
    """Link name-only records to identified clusters by canonical name.

    A transcript export without a participant list (Zoom VTT) gives its speakers
    no email, phone or LinkedIn, so the identifier rules cannot reach them; at
    small scale the probabilistic stage has too few observed pairs to score them
    either (2026-12-08: the live e2e extraction tests failed exactly here — the
    speakers' threads were never extracted, so no current_company/current_title
    fact ever existed). A record carrying no identifier of any kind joins an
    identified cluster when exactly one cluster carries its canonical name —
    nickname-canonicalised first, surname equal or Jaro-Winkler at least 0.88.

    One cluster or nothing: two identified people sharing a name are never
    merged on a guess, and two name-only records are never guessed together
    (the pass links speakers to ATS records, not speakers to each other).
    """
    identified = [r for r in records if r.emails or r.phone or r.linkedin_url]
    name_only = [r for r in records if not (r.emails or r.phone or r.linkedin_url)]
    if not identified or not name_only:
        return []

    first_index: dict[str, list[IdentityRecord]] = {}
    for r in identified:
        first, surname = canonicalise_first_name(r.first_name), r.surname
        if first and surname:
            first_index.setdefault(first, []).append(r)

    # Cluster roots and one representative member each, taken after the
    # identifier pass so ambiguity is counted over settled clusters. Stale
    # roots stay safe later in the loop: union() resolves through find().
    root_of = {r.key: uf.find(r.key) for r in identified}
    member_of: dict[object, tuple] = {}
    for key, root in root_of.items():
        member_of.setdefault(root, key)

    merge_groups: list[frozenset] = []
    for r in name_only:
        first, surname = canonicalise_first_name(r.first_name), r.surname
        if not first or not surname:
            continue
        matched: set[object] = set()
        for cand in first_index.get(first, ()):
            if cand.surname == surname or _jaro_winkler(cand.surname, surname) >= SURNAME_SIMILARITY:
                matched.add(root_of[cand.key])
        if len(matched) != 1:
            continue  # no match, or two identified people share the name: never guess
        rep = member_of[next(iter(matched))]
        if uf.union(r.key, rep):
            merge_groups.append(frozenset((r.key, rep)))
    return merge_groups