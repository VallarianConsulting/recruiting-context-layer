"""Chunkers without a database, plus static checks on migration 0008."""

from __future__ import annotations

import json
import re

import pytest

from recruiting_context_layer.chunking import (
    ChunkingError, chunk_email, chunk_note, chunk_transcript, estimate_tokens,
)
from tests.paths import MIGRATIONS_DIR

P = [{"source": "gmail", "source_record_id": "a@x.test"}, {"source": "gmail", "source_record_id": "b@x.test"}]


def test_email_message_is_exactly_one_chunk_even_when_long():
    short = chunk_email("hi", subject="Hello", participants=P)
    long_body = "word " * 20000
    long = chunk_email(long_body, subject="Hello", participants=P)
    assert len(short) == 1 and len(long) == 1
    assert long[0].content.startswith("Subject: Hello")
    assert long[0].token_count == estimate_tokens(long[0].content) > 20000
    assert long[0].parties == (("gmail", "a@x.test"), ("gmail", "b@x.test"))


def test_email_without_participants_is_unattributed_and_blank_body_has_no_chunk():
    assert chunk_email("text")[0].unattributed
    assert chunk_email("   \n") == []


def test_note_is_one_chunk():
    c = chunk_note("Call went well.\nSecond line.", participants=[{"source": "lever", "source_record_id": "opp-1"}])
    assert len(c) == 1 and c[0].parties == (("lever", "opp-1"),) and not c[0].unattributed


def test_transcript_one_chunk_per_turn_with_speaker():
    turns = [{"turn_index": 0, "speaker": "Ann", "start": 0, "end": 1, "text": "Hello"},
             {"turn_index": 1, "speaker": "Ann", "start": 1, "end": 2, "text": "Again"},
             {"turn_index": 2, "speaker": "Bob", "start": 2, "end": 3, "text": "Hi"}]
    c = chunk_transcript(json.dumps(turns), source="zoom", transcript_id="t1")
    assert [x.content for x in c] == ["Ann: Hello", "Ann: Again", "Bob: Hi"]
    assert [x.speaker for x in c] == ["Ann", "Ann", "Bob"]
    assert c[2].parties == (("zoom", "t1#Bob"),) and [x.seq for x in c] == [0, 1, 2]


def test_transcript_null_speaker_is_unattributed():
    c = chunk_transcript(json.dumps([{"speaker": None, "text": "who?"}]), source="zoom", transcript_id="t1")
    assert c[0].unattributed and c[0].parties == () and c[0].speaker is None


@pytest.mark.parametrize("bad", ["not json", '{"a": 1}', '[{"speaker": "A"}]'])
def test_transcript_bad_content_is_a_clear_error(bad):
    with pytest.raises(ChunkingError):
        chunk_transcript(bad, source="zoom", transcript_id="t1")


def test_estimate_tokens_is_documented_approximation():
    assert estimate_tokens("") == 0 and estimate_tokens("abcd") == 1 and estimate_tokens("abcde") == 2


def test_0008_adds_no_agent_write_policy_or_grant():
    sql = (MIGRATIONS_DIR / "0008_chunk_tags.sql").read_text()
    code = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))
    assert not re.search(r"create\s+policy|\bgrant\b|alter\s+policy|drop\s+policy|agent_readonly", code, re.I)
    assert "using gin (person_ids)" in code
