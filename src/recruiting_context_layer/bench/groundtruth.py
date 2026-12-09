"""Loader for the ground-truth + dataset JSON files (contract: docs/benchmark.md)."""
from __future__ import annotations

import json
from pathlib import Path

from .interfaces import Dataset, Person, SearchSpec

SCHEMA_VERSION = 1


class GroundTruthError(ValueError):
    """The ground-truth or dataset file does not match the documented contract."""


def _load_json(path: Path, what: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise GroundTruthError(f"{what} file not found: {path}") from e
    except json.JSONDecodeError as e:
        raise GroundTruthError(f"{what} file {path} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise GroundTruthError(f"{what} file {path}: top level must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise GroundTruthError(
            f"{what} file {path}: schema_version must be {SCHEMA_VERSION}, got {data.get('schema_version')!r}")
    return data


def _need(obj: dict, key: str, typ: type, where: str):
    if not isinstance(obj, dict) or key not in obj:
        raise GroundTruthError(f"{where}: missing required field '{key}'")
    if not isinstance(obj[key], typ):
        raise GroundTruthError(f"{where}: field '{key}' must be {typ.__name__}")
    return obj[key]


def _str_list(obj: dict, key: str, where: str) -> list[str]:
    vals = _need(obj, key, list, where)
    if not all(isinstance(v, str) and v for v in vals):
        raise GroundTruthError(f"{where}: '{key}' must be a list of non-empty strings")
    return vals


class JsonGroundTruth:
    def __init__(self, path: str | Path):
        data = _load_json(Path(path), "ground-truth")
        self.dataset_id: str = _need(data, "dataset_id", str, "ground-truth")
        self._right: dict[str, set[str]] = {}
        for i, s in enumerate(_need(data, "searches", list, "ground-truth")):
            where = f"ground-truth searches[{i}]"
            sid = _need(s, "search_id", str, where)
            if sid in self._right:
                raise GroundTruthError(f"{where}: duplicate search_id {sid!r}")
            self._right[sid] = set(_str_list(s, "right_fit_ids", where))
        self._facts: dict[str, set[str]] = {}
        for i, p in enumerate(_need(data, "people", list, "ground-truth")):
            where = f"ground-truth people[{i}]"
            pid = _need(p, "person_id", str, where)
            if pid in self._facts:
                raise GroundTruthError(f"{where}: duplicate person_id {pid!r}")
            self._facts[pid] = set(_str_list(p, "facts", where))
        for sid, ids in self._right.items():
            unknown = ids - self._facts.keys()
            if unknown:
                raise GroundTruthError(
                    f"search {sid!r}: right_fit_ids not listed under people: {sorted(unknown)}")

    def search_ids(self) -> list[str]:
        return list(self._right)

    def right_fit_ids(self, search_id: str) -> set[str]:
        if search_id not in self._right:
            raise GroundTruthError(f"unknown search_id {search_id!r} in ground truth")
        return set(self._right[search_id])

    def person_facts(self, person_id: str) -> set[str]:
        return set(self._facts.get(person_id, set()))

    def all_person_ids(self) -> set[str]:
        return set(self._facts)


def load_dataset(path: str | Path) -> Dataset:
    data = _load_json(Path(path), "dataset")
    did = _need(data, "dataset_id", str, "dataset")
    people = []
    for i, p in enumerate(_need(data, "people", list, "dataset")):
        where = f"dataset people[{i}]"
        people.append(Person(
            person_id=_need(p, "person_id", str, where), name=_need(p, "name", str, where),
            ats_text=p.get("ats_text", ""), mailbox_text=p.get("mailbox_text", "")))
    searches = []
    for i, s in enumerate(_need(data, "searches", list, "dataset")):
        where = f"dataset searches[{i}]"
        searches.append(SearchSpec(_need(s, "search_id", str, where), _need(s, "query", str, where)))
    return Dataset(did, tuple(people), tuple(searches))
