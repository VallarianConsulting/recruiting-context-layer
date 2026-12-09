"""The admin screens' plain functions: no database, no web server."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")

from recruiting_context_layer.admin.people import ago, explain_pair, fmt_date  # noqa: E402
from recruiting_context_layer.admin.sync import SOURCES  # noqa: E402


def card(name, email=None, phone=None, role=None, last=None, linkedin=None):
    parts = name.split()
    return {"name": name, "email": email, "phone": phone, "role": role, "last_contact": last, "linkedin": linkedin,
            "first": parts[0], "last": parts[-1] if len(parts) > 1 else ""}


def day(d):
    return datetime(2026, 12, d, tzinfo=timezone.utc)


def test_a_known_short_form_a_shared_phone_and_a_company_are_named():
    a = card("Robert Reyes", "r@northgate.io", "(512) 555-0148", "VP Engineering, Northgate", day(1))
    b = card("Bob Reyes", "bob@gmail.com", "512-555-0148", "Head of Eng, Northgate", day(4))
    same, diff = explain_pair(a, b)
    assert same == ["same phone number", "Bob is a known short form of Robert", "same company", "overlapping dates"]
    assert diff == ["different email addresses"]


def test_an_unknown_short_form_is_described_as_looking_like_one_and_unrelated_names_differ():
    same, _ = explain_pair(card("Jonathan Reyes"), card("Jon Reyes"))
    assert same == ["Jon looks like a short form of Jonathan"]
    same, diff = explain_pair(card("Ada Lovelace", phone="1"), card("Grace Hopper", phone="2"))
    assert same == [] and diff == ["different phone numbers", "different first names", "different last names"]


def test_same_name_and_same_email_and_linkedin():
    a = card("Pat Quill", "p@x.test", linkedin="https://linkedin.com/in/pq/")
    b = card("Pat Quill", "P@X.TEST", linkedin="https://LINKEDIN.com/in/pq")
    same, diff = explain_pair(a, b)
    assert same == ["same email address", "same LinkedIn profile", "same name"] and diff == []


def test_dates_far_apart_are_not_overlapping():
    same, _ = explain_pair(card("A B", last=datetime(2026, 1, 1, tzinfo=timezone.utc)), card("A B", last=day(1)))
    assert "overlapping dates" not in same


@pytest.mark.parametrize("seconds,text", [(None, "never"), (5, "just now"), (240, "4 min ago"), (3600, "60 min ago"),
                                          (7200, "2 h ago"), (90000, "25 h ago"), (86400 * 3, "3 days ago")])
def test_ago(seconds, text):
    assert ago(seconds) == text


def test_dates():
    assert fmt_date(day(4)) == "Dec 4" and fmt_date(None) == "none yet"


def test_every_source_has_a_sensible_slow_limit():
    assert [s.key for s in SOURCES] == ["lever", "gmail", "calendar", "transcripts", "scores"]
    assert all(10 <= s.slow_after_minutes <= 240 for s in SOURCES)


def test_a_typed_percent_in_people_search_is_escaped_to_match_literally():
    """The % an admin types into the /people search must match a literal %, not "anything starting with what they typed"."""
    from recruiting_context_layer.admin import people

    recorded: dict = {}

    class FakeCursor:
        description = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            recorded["params"] = params

        def fetchall(self):
            return []

    class FakeConn:
        def cursor(self, **kwargs):
            return FakeCursor()

    people.search_people(FakeConn(), "100%")
    params = recorded["params"]
    # Every ILIKE slot carries the same escaped pattern: the typed % arrives as \%,
    # so "100%" can only match a name, email or phone that literally contains "100%".
    assert params[:6] == ("%100\\%%",) * 6
    assert params[6] == 25
