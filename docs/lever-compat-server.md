# Lever-API-compatible local server

A Lever-API-compatible server for local development. It serves the part of Lever's public REST API
that the Lever connector reads, from an in-memory store loaded from a JSON file. Moving to Lever's
own sandbox is a configuration change: set the connector's base URL to `https://api.lever.co/v1` and
its API key to the real one. Nothing else in the connector changes.

Source of truth for the behaviour below: the Lever developer documentation,
https://hire.lever.co/developer/documentation (read 2026-12-08). Section names are quoted so each
claim can be checked.

## Run it

```bash
pip install -e '.[lever]'
python -m recruiting_context_layer.lever_compat \
    --data tests/fixtures/lever_compat/lever_compat_small.json --port 8765 --api-key local-key
curl -u local-key: http://127.0.0.1:8765/v1/stages
```

| Setting | Flag | Environment |
|---|---|---|
| Data file | `--data` | `LEVER_COMPAT_DATA` |
| API keys (repeatable / comma list) | `--api-key` | `LEVER_COMPAT_API_KEYS` |
| Port | `--port` | `LEVER_COMPAT_PORT` |
| Webhook targets from a file | `--webhooks <json>` | |
| Rate limit | `--rate`, `--burst` | |

A missing, unparsable or inconsistent data file (unknown stage or contact reference, duplicate id)
stops the process with exit code 2 and a message on stderr. It never starts empty.

The fixture is regenerated deterministically with
`python tests/fixtures/lever_compat/generate_fixture.py > tests/fixtures/lever_compat/lever_compat_small.json`.
Data file layout: top-level keys `stages`, `archiveReasons`, `contacts`, `opportunities`, `notes`
(notes are keyed by opportunity id). Objects use Lever's field names.

## What is implemented (all under `/v1`)

| Endpoint | Lever section |
|---|---|
| `GET /opportunities` | Opportunities, "List all opportunities" |
| `GET /opportunities/{id}` | Opportunities, "Retrieve a single opportunity" |
| `GET /opportunities/deleted` | Opportunities, deleted opportunities |
| `PUT /opportunities/{id}/stage` | "Change an Opportunity's current stage" |
| `PUT /opportunities/{id}/archived` | "Update opportunity archived state" (null reason unarchives) |
| `GET/POST /opportunities/{id}/notes`, `GET .../notes/{note}` | Notes |
| `GET /contacts/{id}` | Contacts |
| `GET /stages`, `GET /stages/{id}` | Stages, "List all stages" / "Retrieve a single stage" |
| `GET /archive_reasons` | Archive Reasons |
| `GET/POST /webhooks`, `DELETE /webhooks/{id}` | "Webhooks via the API" |

**Candidates vs opportunities.** Lever's "Candidates" section states the candidates endpoints were
deprecated in 2020 in favour of Opportunities plus Contacts. This server implements opportunities and
contacts (`expand=contact` returns the contact inline) and does not implement `/candidates`.

**Opportunity list filters:** `stage_id`, `archived`, `archive_reason_id`, `tag`, `origin`, `email`,
`contact_id`, `confidentiality` (default non-confidential), `created_at_start/end`,
`updated_at_start/end`, `advanced_at_start/end`, `archived_at_start/end`. Start and end are
millisecond timestamps. `expand` supports `stage` and `contact`.
Filters Lever documents that are not implemented: `include`, `source`, `posting_id`,
`archived_posting_id`, `snoozed`.

**Envelope and paging** ("Pagination", "Lists"): `{"data": [...], "hasNext": bool, "next": "<token>"}`;
`next` is absent on the last page. `limit` is 1 to 100 (default 100; anything else is a 400).
`offset` accepts only a token a previous response returned; any other value is a 400. Tokens are
keyset-based, so a record added or changed between pages is never skipped or repeated.
Order is newest `createdAt` first.

**Errors** ("Responses and Errors"): body `{"code": "...", "message": "..."}`. Lever's page shows one
code, `ResourceNotFound`; the codes `Unauthorized`, `BadRequest` and `TooManyRequests` are this
server's choice for 401, 400 and 429.

**Auth** ("Authentication", Basic Auth): API key as the username, blank password. Missing or wrong
key returns 401 with `WWW-Authenticate: Basic`. Lever's OAuth flow for partner integrations is not
implemented. The documented HTTPS requirement is not enforced locally.

**Rate limits** ("Rate Limits"): a per-key token bucket, 10 requests/second steady with bursts of 20,
no per-endpoint limits. Lever's page documents no rate-limit response headers, so none are sent on
success. A request over the limit gets 429 with a `Retry-After` header (whole seconds), the form a
connector's backoff should honour. Requests that fail authentication do not consume a key's tokens.

**Webhooks** ("Webhooks", "Securing webhooks", "Event payloads"): register a target with
`POST /v1/webhooks` (`url`, `event`, optional `configuration.conditions.origins`) or with a
`--webhooks` file. The creation response returns `configuration.signatureToken`. Events fired when
data changes:

| Event | Fired by |
|---|---|
| `candidateStageChange` | `PUT .../stage` (data: `fromStageId`, `toStageId`) |
| `candidateArchiveChange` | `PUT .../archived` (data: `fromArchived`, `toArchived`, null when active) |
| `candidateHired` | archiving with a `hired` archive reason |
| `applicationCreated` | `POST /_local/opportunities` |
| `candidateDeleted` | `DELETE /_local/opportunities/{id}` |

Delivery is an HTTP POST with `User-Agent: Lever-Webhooks` and JSON body
`{id, event, triggeredAt, data, token, signature}`. `token` is 48 random characters. `signature` is the
hex HMAC-SHA256 of `token + triggeredAt` keyed with the signing token, as in Lever's documented
verification sample. A 2xx response acknowledges; anything else is retried up to five attempts.
`recruiting_context_layer.lever_compat.verify_signature(signing_token, body)` is the receiver-side check.
Origin conditions are applied to the four events Lever documents as configurable. Interview and
contact events are accepted at registration but nothing in this server fires them.

**Mutations and incremental sync.** Adding a note, changing stage, archiving or unarchiving, and
creating an opportunity each advance the opportunity's `updatedAt` (strictly increasing), and
`updated_at_start` then returns it. A note also sets `lastInteractionAt`. Deleted opportunities leave
the main list, appear in `GET /opportunities/deleted`, and fire `candidateDeleted`.

## Not Lever's API

Lever's public API has no delete-opportunity or create-application call, so the server adds two
local controls so those events can be exercised: `POST /_local/opportunities`,
`DELETE /_local/opportunities/{id}`, plus `GET /_local/webhook-deliveries` (delivery history). They
use the same Basic auth. A connector must not call them against Lever.

## Differences to know about

- Lever's documentation says its `updated_at_*` filter matches any change on the opportunity and is not
  the `updatedAt` field. This server filters on `updatedAt`, and end is inclusive. Lever's end
  boundary behaviour is unverified.
- Archive state is returned as the nested `archived: {archivedAt, reason}` object from the attribute
  list. Lever's JSON examples show flat `archivedAt`/`archiveReason`; the page is inconsistent.
- Opportunity objects carry the documented fields the fixture provides; `owner`, `followers` and
  `applications` are ids and are not expandable beyond `stage` and `contact`.
- Note updates and deletes (`PUT`/`DELETE .../notes/{id}`) and the webhook `PUT` are not implemented.

## Tests

```bash
pip install -e '.[dev,lever]'
python -m pytest -q tests/test_lever_compat_api.py tests/test_lever_compat_cli.py
```

They cover: pagination visits every record once (several limits, and a record changed between
pages), limit 0/101 rejected, bad cursors rejected, bad auth 401, 429 with `Retry-After` and recovery,
signature verifies while tampered or wrong-key signatures fail, an updated record appearing in an
`updated_at_start` query, malformed data files failing loudly, and a real server process started with
the CLI delivering a signed webhook to a local receiver.
