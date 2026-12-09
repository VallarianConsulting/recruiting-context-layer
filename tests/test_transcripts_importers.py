from pathlib import Path

import pytest

from recruiting_context_layer.importers.transcripts import (
    EmptyTranscriptError,
    MalformedTranscriptError,
    TranscriptError,
    UnknownFormatError,
    detect_format,
    import_corecruit,
    import_meet,
    import_transcript,
    import_zoom,
)

FX = Path(__file__).parent / "fixtures" / "transcripts"


def rows(turns):
    return [(t.turn_index, t.speaker, t.start, t.end, t.text) for t in turns]


def test_zoom_a_merges_same_speaker_and_keeps_unlabeled():
    turns = import_transcript(FX / "zoom_interview_a.transcript.vtt")
    assert {t.source for t in turns} == {"zoom"}
    assert {t.transcript_id for t in turns} == {"zoom_interview_a"}
    assert rows(turns) == [
        (0, "Priya Raman", 3.12, 6.48, "Thanks for joining, José. Shall we start?"),
        (1, "José Núñez", 6.9, 12.2,
         "Yes, happy to. I have been VP of Engineering for four years."),
        (2, None, 12.8, 13.1, "Okay."),
        (3, "Priya Raman", 14.0, 18.75, "What would make you consider a move?"),
    ]


def test_zoom_a_unmerged_keeps_every_cue():
    turns = import_zoom(FX / "zoom_interview_a.transcript.vtt", merge=False)
    assert [t.speaker for t in turns] == [
        "Priya Raman", "José Núñez", "José Núñez", None, "Priya Raman"]


def test_zoom_b_out_of_order_hours_multiline_nonascii():
    turns = import_zoom(FX / "zoom_interview_b.transcript.vtt")
    assert rows(turns) == [
        (0, "Zoë Müller", 3598.0, 3601.5, "Notice period is three months, but negotiable."),
        (1, "Sam Okoye", 3601.0, 31.0, "Understood. That cue is out of order on purpose."),
        (2, "Zoë Müller", 3605.0, 3608.0, "Compensation: around 350k base."),
    ]


def test_meet_a():
    turns = import_transcript(FX / "meet_entries_a.json")
    assert {t.transcript_id for t in turns} == {"tr001"}
    assert rows(turns) == [
        (0, "conferenceRecords/abc123/participants/p1", 0.0, 3.5, "Welcome, thanks for making time."),
        (1, "conferenceRecords/abc123/participants/p2", 4.0, 7.0,
         "Glad to be here. I am open to relocating."),
    ]


def test_meet_b_order_offsets_timezone_missing_participant():
    turns = import_meet(FX / "meet_entries_b.json")
    # file order kept; offsets relative to the earliest startTime in the file
    assert rows(turns) == [
        (0, "conferenceRecords/xyz789/participants/Zoë Müller", 20.0, 22.0,
         "Second entry in time, listed first."),
        (1, "conferenceRecords/xyz789/participants/p9", 0.0, 3.0,
         "Earliest in time, listed second."),
        (2, None, 30.0, 31.0, "Entry with no participant."),
    ]


def test_corecruit_a():
    turns = import_transcript(FX / "corecruit_export_a.json")
    assert {(t.source, t.transcript_id) for t in turns} == {("corecruit", "cc-0001")}
    assert rows(turns) == [
        (0, "Dana Whitfield", 0.0, 6.0, "Tell me about your last role. Take your time."),
        (1, "Aiko Tanaka", 6.5, 12.0, "I led a platform team of twelve."),
        (2, None, 12.0, 12.8, "[inaudible]"),
    ]


def test_corecruit_b_out_of_order_nonascii():
    turns = import_corecruit(FX / "corecruit_export_b.json")
    assert rows(turns) == [
        (0, "Łukasz Kowalski", 40.0, 44.0, "I would need a relocation package."),
        (1, "Dana Whitfield", 10.0, 15.0, "Out of order on purpose. And a second cue from Dana."),
    ]


def test_detect_format():
    assert detect_format(FX / "zoom_interview_a.transcript.vtt") == "zoom"
    assert detect_format(FX / "meet_entries_a.json") == "meet"
    assert detect_format(FX / "corecruit_export_a.json") == "corecruit"


@pytest.mark.parametrize("name", sorted(p.name for p in FX.glob("*_*.*") if "bad" not in p.name
                                        and p.name != "unknown_format.txt"))
def test_round_trip_determinism(name):
    assert import_transcript(FX / name) == import_transcript(FX / name)


# ---- refusal / error cases: never a silent empty list ----

def test_zoom_bad_timestamp_reports_file_and_line():
    with pytest.raises(MalformedTranscriptError) as ei:
        import_transcript(FX / "zoom_bad_timestamp.vtt")
    assert ei.value.line == 8
    assert "zoom_bad_timestamp.vtt:8" in str(ei.value)
    assert "bad timestamp" in str(ei.value)


def test_zoom_missing_header():
    with pytest.raises(MalformedTranscriptError, match="WEBVTT") as ei:
        import_zoom(FX / "zoom_bad_no_header.vtt")
    assert ei.value.line == 1


def test_empty_file():
    with pytest.raises(EmptyTranscriptError):
        import_transcript(FX / "zoom_bad_empty.vtt")


def test_header_only_vtt_is_not_silent_empty(tmp_path):
    f = tmp_path / "h.vtt"
    f.write_text("WEBVTT\n\n")
    with pytest.raises(EmptyTranscriptError):
        import_transcript(f)


def test_unknown_format():
    with pytest.raises(UnknownFormatError) as ei:
        import_transcript(FX / "unknown_format.txt")
    assert isinstance(ei.value, TranscriptError)
    assert "unknown_format.txt" in str(ei.value)


def test_meet_bad_time():
    with pytest.raises(MalformedTranscriptError, match="bad startTime"):
        import_transcript(FX / "meet_bad_time.json")


def test_corecruit_bad_segment():
    with pytest.raises(MalformedTranscriptError, match="segment 0"):
        import_transcript(FX / "corecruit_bad.json")


def test_invalid_json_has_line(tmp_path):
    f = tmp_path / "x.json"
    f.write_text('{\n "transcriptEntries": [\n')
    with pytest.raises(MalformedTranscriptError) as ei:
        import_transcript(f)
    assert ei.value.line is not None
