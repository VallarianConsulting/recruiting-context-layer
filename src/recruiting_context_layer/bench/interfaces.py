"""Interfaces the harness is wired against."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class SearchSpec:
    search_id: str
    query: str


@dataclass(frozen=True)
class Person:
    person_id: str
    name: str
    ats_text: str = ""
    mailbox_text: str = ""


@dataclass(frozen=True)
class Dataset:
    dataset_id: str
    people: tuple[Person, ...]
    searches: tuple[SearchSpec, ...]


@dataclass
class RetrievalResult:
    """Ranked person ids (best first). ``briefs`` maps person_id to the fact
    strings a brief states about that person; None when the retriever writes no briefs.
    ``elapsed_s`` is set by the runner from the wall time of the call."""
    ranked_ids: list[str]
    briefs: dict[str, list[str]] | None = None
    elapsed_s: float | None = None


@runtime_checkable
class GroundTruth(Protocol):
    def search_ids(self) -> list[str]: ...
    def right_fit_ids(self, search_id: str) -> set[str]: ...
    def person_facts(self, person_id: str) -> set[str]: ...
    def all_person_ids(self) -> set[str]: ...


@runtime_checkable
class Retriever(Protocol):
    name: str

    def search(self, spec: SearchSpec) -> RetrievalResult: ...
