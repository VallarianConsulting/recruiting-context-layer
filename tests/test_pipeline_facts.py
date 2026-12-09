"""The database-backed fact source: extraction rows read through the matcher's FactSource seam.

The conversion tests are pure; the database tests skip, naming the reason, when RCL_TEST_DATABASE_URL is unset.
"""

from __future__ import annotations

import json

import psycopg
import pytest

from recruiting_context_layer.matching import Fact, FactSource, SearchRequirements, StaticFactSource, apply_rules
from recruiting_context_layer.matching.facts import DbFactSource, default_fact_source, facts_from_extraction
from recruiting_context_layer.matching.matcher import Match
from recruiting_context_layer.matching.rules import parse_comp_floor
from tests.test_pipeline_world import drop_db, scratch_db


# ------------------------------------------------------------------------------------------- conversion

def test_title_company_and_industry_become_the_matchers_facts():
    title = facts_from_extraction("current_title", {"value": "Vice President of Sales"}, "c1")
    assert [(f.field, f.value) for f in title] == [("title", "Vice President of Sales"), ("seniority", "vice president")]
    company = facts_from_extraction("current_company", {"value": "Acme"}, "c2", {"Acme": "software"})
    assert [(f.field, f.value) for f in company] == [("employer", "Acme"), ("industry", "software")]
    assert [f.field for f in facts_from_extraction("current_company", {"value": "Unknown Co"}, "c2", {"Acme": "software"})] == ["employer"]
    assert all(f.chunk_id in ("c1", "c2") for f in title + company)


@pytest.mark.parametrize("value,floor", [
    ({"amount_min": 294000, "amount_max": 330000, "currency": "USD", "period": "year"}, 294000),
    ({"amount_min": 210000, "amount_max": None, "currency": "USD", "period": "year"}, 210000),
    ({"amount_min": 18500, "amount_max": 21000, "currency": "USD", "period": "month"}, 222000),     # annualised
    ({"amount_min": 95, "amount_max": None, "currency": "USD", "period": "hour"}, 197600),
    ({"amount_min": 187250, "amount_max": 201000, "currency": "USD", "period": "year"}, 187250),   # not a round thousand
])
def test_compensation_text_is_what_the_hard_rules_parse(value, floor):
    [fact] = facts_from_extraction("compensation", value, "c")
    assert fact.field == "compensation" and parse_comp_floor(fact.value) == floor


def test_relocation_location_and_skills_use_the_words_the_rules_look_for():
    assert facts_from_extraction("relocation", {"value": "open"}, "c")[0].value == "open to relocating"
    assert facts_from_extraction("relocation", {"value": "not_open"}, "c")[0].value == "not relocating"
    assert facts_from_extraction("location", {"value": "Boston, MA"}, "c")[0] == Fact("location", "Boston, MA", "c")
    assert facts_from_extraction("skills", {"values": ["API design", "hiring"]}, "c")[0].value == "API design, hiring"


def test_fields_the_matcher_does_not_use_produce_no_facts():
    for field, value in (("notice_period", {"amount": 4, "unit": "weeks"}), ("interest_level", {"value": "high"}),
                         ("objections", {"values": ["commute"]}), ("compensation", {"amount_min": "x"}),
                         ("relocation", {"value": "maybe"}), ("current_title", {})):
        assert facts_from_extraction(field, value, "c") == []


def test_default_fact_source_is_the_database_when_one_is_configured():
    static = StaticFactSource({"p": [Fact("title", "x", "c")]})
    assert default_fact_source(None, fallback=static) is static
    assert list(default_fact_source(None).facts_for("anyone")) == []
    assert isinstance(default_fact_source(object()), DbFactSource)
    assert isinstance(DbFactSource(object()), FactSource)       # satisfies the matcher's seam


# ------------------------------------------------------------------------------------------- database

@pytest.fixture(scope="module")
def conn(database_url):
    name, dsn = scratch_db(database_url, "facts")
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c
    drop_db(database_url, name)


@pytest.fixture()
def person(conn):
    conn.execute("truncate people, documents, interactions, chunks, extractions, companies cascade")
    pid = conn.execute("insert into people (id_code, display_name) values ('C-000001', 'Pat') returning id").fetchone()[0]
    return str(pid)


def add(conn, pid, field, value, *, state="auto", at="2026-03-01", conf=0.9):
    doc = conn.execute("insert into documents (source, source_record_id, format, content, occurred_at) "
                       "values ('zoom', gen_random_uuid()::text, 'plain', 'x', %s) returning id", (at,)).fetchone()[0]
    chunk = conn.execute("insert into chunks (document_id, seq, content, occurred_at) values (%s, 0, 'x', %s) returning id",
                         (doc, at)).fetchone()[0]
    conn.execute("insert into extractions (document_id, chunk_id, person_id, field, value, confidence, review_state) "
                 "values (%s, %s, %s, %s, %s::jsonb, %s, %s)", (doc, chunk, pid, field, json.dumps(value), conf, state))
    return str(chunk)


def test_rows_are_read_with_the_chunk_that_states_them(conn, person):
    chunk = add(conn, person, "current_title", {"value": "Director of Data"})
    facts = DbFactSource(conn).facts_for(person)
    assert [(f.field, f.value, f.chunk_id) for f in facts] == [("title", "Director of Data", chunk), ("seniority", "director", chunk)]
    assert list(DbFactSource(conn).facts_for("00000000-0000-0000-0000-000000000000")) == []


def test_facts_waiting_for_review_or_rejected_do_not_count_unless_asked(conn, person):
    add(conn, person, "relocation", {"value": "not_open"}, state="queued")
    add(conn, person, "location", {"value": "Boston"}, state="rejected")
    add(conn, person, "current_company", {"value": "Acme"}, state="approved")
    assert [f.field for f in DbFactSource(conn).facts_for(person)] == ["employer"]
    assert {f.field for f in DbFactSource(conn, include_queued=True).facts_for(person)} == {"employer", "relocation"}


def test_the_newest_statement_wins_for_single_valued_fields(conn, person):
    add(conn, person, "location", {"value": "Boston"}, at="2026-01-01")
    add(conn, person, "location", {"value": "Denver"}, at="2026-06-01")
    add(conn, person, "skills", {"values": ["analytics"]}, at="2026-01-01")
    add(conn, person, "skills", {"values": ["forecasting"]}, at="2026-06-01")
    by = {}
    for f in DbFactSource(conn).facts_for(person):
        by.setdefault(f.field, []).append(f.value)
    assert by["location"] == ["Denver"] and sorted(by["skills"]) == ["analytics", "forecasting"]


def test_industry_comes_from_the_companies_table(conn, person):
    conn.execute("insert into companies (name, industry) values ('Acme', 'robotics')")
    add(conn, person, "current_company", {"value": "Acme"})
    assert {f.field: f.value for f in DbFactSource(conn).facts_for(person)} == {"employer": "Acme", "industry": "robotics"}


def test_the_hard_rules_run_on_database_facts(conn, person):
    add(conn, person, "relocation", {"value": "not_open"})
    add(conn, person, "location", {"value": "Boston"})
    add(conn, person, "compensation", {"amount_min": 300000, "amount_max": 330000, "currency": "USD", "period": "year"})
    source = DbFactSource(conn)
    far = apply_rules([Match(person, 0.8)], source, SearchRequirements(location="Singapore", salary_max=250000))
    assert far[0].flags == ["won't relocate", "above range"]
    near = apply_rules([Match(person, 0.8)], source, SearchRequirements(location="Boston", salary_max=350000))
    assert near[0].flags == []
