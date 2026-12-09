"""The honest "old way": tokenized keyword match over ATS + mailbox text."""
from __future__ import annotations

import re

from .interfaces import Dataset, RetrievalResult, SearchSpec

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an and the of for to in at with or is on".split())


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


class KeywordRetriever:
    """Ranks people by how many distinct query tokens appear in their ATS or
    mailbox text (ties broken by person_id). People matching no token are not returned."""
    name = "before"

    def __init__(self, dataset: Dataset):
        self._docs = {p.person_id: set(tokenize(f"{p.name} {p.ats_text} {p.mailbox_text}"))
                      for p in dataset.people}

    def search(self, spec: SearchSpec) -> RetrievalResult:
        q = set(tokenize(spec.query))
        scored = [(len(q & toks), pid) for pid, toks in self._docs.items()]
        ranked = [pid for score, pid in sorted(scored, key=lambda x: (-x[0], x[1])) if score > 0]
        return RetrievalResult(ranked_ids=ranked)
