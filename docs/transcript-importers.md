# Transcript importers

File importers for interview transcripts. They read exported files, they do not call vendor APIs.
Code: `src/recruiting_context_layer/importers/transcripts/`. Standard library only, no new dependencies.

```python
from recruiting_context_layer.importers.transcripts import import_transcript
turns = import_transcript("call.vtt")   # format auto-detected from content
```

## Normalized record

`Turn` (frozen dataclass): `source` ("zoom" | "meet" | "corecruit"), `transcript_id`, `turn_index`,
`speaker`, `start`, `end`, `text`.

- `start` / `end` are **seconds as float**. Zoom and CoRecruit: offset from recording start. Meet: the API
  only gives wall-clock times, so seconds are measured from the earliest `startTime` in the file.
- `speaker` is the raw label as given, never normalized. It is `None` when the source has no label for
  that cue.
- Order is **file order**. Out-of-order timestamps are kept as they are; nothing is sorted.
- **Merging.** The retrieval layer chunks transcripts by speaker turn, so consecutive cues from the same
  speaker are merged into one turn: text joined with a space, `start` of the first cue, `end` of the last
  cue (file order, so with out-of-order input `end` can be less than `start`; that is the visible trace of
  the disorder). Cues with `speaker=None` are never merged. `turn_index` is renumbered from 0 after merging.
  Pass `merge=False` for one turn per cue.

## Formats

### Zoom: cloud recording transcript (WebVTT)
Zoom's recordings API lists files with `file_type` `TRANSCRIPT` (VTT in cloud recordings) and `CC`
(closed captions, VTT) (<https://developers.zoom.us/docs/api/meetings/#tag/cloud-recording/GET/meetings/{meetingId}/recordings>).
Real files seen in Zoom developer-forum posts have numbered cues, `HH:MM:SS.mmm --> HH:MM:SS.mmm` timing and
`Name: text` lines, and some cues with no speaker prefix
(<https://devforum.zoom.us/t/rec-download-meet-vtt-cloud-recording-transcript-only-string-format/75688>).
Zoom's support pages say the transcript is a separate VTT file with timestamped sections
(<https://www.zoom.com/en/products/virtual-meetings/support/audio-transcription/>); forum reports disagree on
whether speaker names are always present, so unlabeled cues are supported.

Parsing rules: `WEBVTT` header required (a leading BOM is tolerated); optional cue id; `NOTE`/`STYLE`/`REGION`
blocks skipped; hours optional in timestamps; multi-line cue text joined with a space. The speaker is the text
before the first `: ` on the cue's first line (at most 60 characters). Limitation: an unlabeled cue whose text
itself starts like `Something: ...` is read as a speaker label. The `transcript_id` is the file name up to
the first dot.

### Google Meet: REST API v2 transcript entries
Input is the JSON from `conferenceRecords.transcripts.entries.list`, an object with a `transcriptEntries`
array and `nextPageToken` (<https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts.entries/list>);
a bare array of entries (pages concatenated) is also accepted. Each `TranscriptEntry` has `name`, `participant`,
`text`, `languageCode`, `startTime`, `endTime`
(<https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts.entries>).
`transcript_id` comes from `name` (`.../transcripts/{id}/entries/{entry}`), else the file name. `speaker` is the
`participant` value exactly as given (a `conferenceRecords/.../participants/...` resource name; resolving it to
a display name needs the separate participants API and is not done here). Timestamps must be ISO 8601 with a
time zone.

**Out of scope:** the Google Doc that Meet saves to Drive (it is a Doc, not an API payload; no documented
plain-text shape was relied on).

### CoRecruit export (format assumed; unverified against a real export)
**No public specification for a CoRecruit transcript export was found.** Searched 2026-12-08: corecruit.com
product pages describe transcripts only as an in-app feature with copy-paste output and mention no API or file
export; the help center index (help.corecruit.com) lists General, Set-up, Integrations, VoIP and Meeting Type
categories with no export article found. This format is therefore **defined by this repo and is not an
official CoRecruit format**:

```json
{"format": "corecruit-export-assumed", "transcript_id": "cc-0001",
 "segments": [{"speaker": "Name or null", "start_seconds": 0.0, "end_seconds": 4.2, "text": "..."}]}
```

It lives alone in `importers/transcripts/corecruit.py`; adopting the real format means replacing that module
(and the detection line in `__init__.py`). Fixtures under `tests/fixtures/transcripts/corecruit_*` carry the same caveat.

## Errors
All derive from `TranscriptError`, which carries `.path`, `.line` (1-based, when known) and prints as
`file:line: message`. Nothing returns an empty list silently.

| Exception | When |
|---|---|
| `EmptyTranscriptError` | empty file, header-only VTT, no entries or segments |
| `MalformedTranscriptError` | missing `WEBVTT` header, bad timestamp, cue without timing or text, cue end before start, invalid JSON, bad entry fields |
| `UnknownFormatError` | content matches no supported format |
