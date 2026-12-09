"""The extraction schema. Every fact carries its source chunk id(s), a confidence and verbatim evidence.

A fact with no citation is invalid by construction (`citations` has min_length 1), so a model answer that
omits sources is refused rather than stored.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citations: list[str] = Field(min_length=1, description="chunk ids the fact is taken from")
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str = Field(min_length=1, description="the words from the cited chunk that state the fact")


class TextFact(_Fact):
    value: str = Field(min_length=1)


class CompensationFact(_Fact):
    amount_min: int = Field(ge=0, description="lower bound in whole currency units, e.g. 294000")
    amount_max: int | None = Field(default=None, ge=0, description="upper bound; null for a single figure")
    currency: str = Field(min_length=3, max_length=3, description="ISO 4217 code, e.g. USD")
    period: Literal["year", "month", "day", "hour"]


class NoticePeriodFact(_Fact):
    amount: int = Field(ge=0)
    unit: Literal["days", "weeks", "months"]


class RelocationFact(_Fact):
    value: Literal["open", "not_open"]


class InterestFact(_Fact):
    value: Literal["high", "medium", "low"]


class ListFact(_Fact):
    values: list[str] = Field(min_length=1)


class Extraction(BaseModel):
    """What the model returns for one candidate in one thread or call. A null field was not stated."""

    model_config = ConfigDict(extra="forbid")

    current_title: TextFact | None = None
    current_company: TextFact | None = None
    compensation: CompensationFact | None = None
    notice_period: NoticePeriodFact | None = None
    location: TextFact | None = None
    relocation: RelocationFact | None = None
    interest_level: InterestFact | None = None
    objections: ListFact | None = None
    skills: ListFact | None = None


FIELD_NAMES: tuple[str, ...] = tuple(Extraction.model_fields)


def json_schema() -> dict:
    return Extraction.model_json_schema()
