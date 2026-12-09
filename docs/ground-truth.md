# Ground truth file shapes

The world generator writes the world and its ground truth to **separate outputs**.
The ground truth is used only to grade the build (M3 identity resolution, M4
extraction, the chunking and benchmark harnesses); nothing in the application
path reads it. World outputs carry no ground-truth identifiers — the leak is
checked by a test.

All files are JSON Lines (one JSON object per line), sorted deterministically.
`rcl-generate-world --ground-truth DIR` writes them; the world goes elsewhere.

## `clusters.jsonl` — one row per person (M3 grading: identity resolution)

```json
{
  "person_id": "uuid",
  "id_code": "C-000422",
  "kind": "candidate | staff",
  "canonical": {
    "first": "...", "last": "...", "nickname": "...|null",
    "id_code": "C-000422", "tier": "vp|c_suite|director|senior|null",
    "relocation": "open to relocating|not relocating|null",
    "emails": ["..."], "phone": "...", "city": "City, ST, USA",
    "current_title": "...", "current_company": "...",
    "prev_title": "...|null", "prev_company": "...|null",
    "linkedin": "...|null", "lever_id": "uuid|null"
  },
  "systems": ["gmail", "calendar", "zoom", "corecruit", "lever"],
  "records": [
    {"source": "gmail", "source_record_id": "<email_id>:from",
     "kind": "...", "name_variant": "...", "email_used": "..."}
  ]
}
```

## `labels.jsonl` — held-out extraction labels (M4 grading)

One row per labeled document; `fields` maps each ground-truth field to its value(s), and
every string value appears verbatim in the document named by `document_id`.

```json
{"document_id": "uuid", "source": "gmail|zoom|corecruit",
  "person_id": "uuid", "id_code": "C-000422",
  "fields": {"current_title": "...", "interest_level": "high|medium|low", ...}}
```

## `fits.jsonl` — per-search right-fit marks

The before/after benchmark: old keyword search vs this system, graded on recall over
the same 120 searches. The criterion is deterministic and repeated in each row:

```json
{"search_id": "uuid", "company_name": "...", "industry": "...",
  "role": "...", "tier": "...", "location": "...",
  "criterion": "same seniority tier AND candidate's current industry matches the client's industry AND candidate is not employed by the client company AND candidate lives in the search city or is open to relocating",
  "good_fit_person_ids": ["uuid", ...], "good_fit_count": 0}
```

## `document_people.jsonl` — every document tagged with its true people

Chunking tests: chunks must never blur candidates. One row per (document, person):

```json
{"document_id": "uuid", "source": "gmail|calendar|zoom|corecruit",
  "role": "author|recipient|attendee|speaker",
  "person_id": "uuid", "id_code": "C-000422",
  "name_variant": "...", "email_used": "...|null", "occurred_at": "ISO-8601"}
```
