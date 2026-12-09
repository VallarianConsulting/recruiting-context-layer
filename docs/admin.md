# Admin screens

Five screens for the people who run the system and are not engineers: how fresh every source is, the pairs the system
could not decide, who fits a search, who is who, and privacy requests. The first three were designed and approved as
images before they were built; the build reuses the approved HTML and CSS unchanged (`src/recruiting_context_layer/admin/static/admin.css`).

Code: `src/recruiting_context_layer/admin/` (FastAPI, Jinja2 templates, no JavaScript framework).

## Run it

```bash
pip install -e '.[db,lever,extraction,identity,admin]'
export DATABASE_URL=postgresql://...          # a login that may SET ROLE admin and recruiter
export RCL_ADMIN_PASSWORD='a long password'   # without it every screen answers 503
rcl-admin                                     # or: python -m recruiting_context_layer.admin   (http://127.0.0.1:8800)
```

| Setting | Meaning |
|---|---|
| `DATABASE_URL` | The Postgres the pipeline writes. Reads run as the `recruiter` role, writes as `admin`, switched with `SET ROLE` on every connection. |
| `RCL_ADMIN_PASSWORD` | The one admin password. Unset: the app refuses to serve anything (503). |
| `RCL_ADMIN_SECRET` | Key that signs the session cookie. Unset: random per process, so a restart signs everyone out. |
| `RCL_ADMIN_SECURE_COOKIE` | `1` marks the cookie Secure; set it behind https. |
| `RCL_ADMIN_STALE_MINUTES` | One "Slow" limit for every source. Default: Lever, Gmail, Calendar 30; transcripts 45; scores 120. |
| `LEVER_BASE_URL`, `LEVER_API_KEY`, `TRANSCRIPTS_DIR` | Where "Run now" syncs from (the connectors' own settings). |
| `RCL_EMBEDDER` | `stub` for the deterministic test embedder; otherwise bge-small on CPU (used by the free-text box and the pipeline). |
| `RCL_ADMIN_HOST`, `RCL_ADMIN_PORT` | Where to listen (default `127.0.0.1:8800`). Put https in front of it before exposing it. |

Sign-in is one password, compared in constant time, and five wrong tries a minute from one address are throttled. The
session cookie is signed, `httponly` and `SameSite=Strict`; every form also carries a token derived from the session,
so a page on another site cannot post to it. The database is the second lock: the read screens run as `recruiter`
(which cannot delete or write redirects) and only the actions that change something open an `admin` connection.

## Deploying behind HTTPS / a proxy

The app binds to localhost by default. Four settings change how the controls above behave once a TLS-terminating
proxy sits in front of it:

- **`RCL_ADMIN_SECURE_COOKIE=1`.** Without it the session cookie is not marked Secure and may travel over plain
  http. Behind https, set it.
- **The login limiter counts per `request.client.host`.** Exposed directly, that is the visitor's address. Behind a
  proxy every request looks like it comes from the proxy: one shared counter, so a burst of wrong passwords locks
  *every* client out for a minute, and rotating addresses grow the counter's memory slowly. Run uvicorn with
  `--proxy-headers --forwarded-allow-ips <the proxy's address>` and the real client is counted instead — or accept
  the shared counter as the trade-off.
- **Sessions are stateless.** Logging out deletes the cookie on the client; one stolen before that stays valid for
  its lifetime (12 h by default). With `RCL_ADMIN_SECRET` unset, a restart mints a new signing key and signs
  everyone out. Set the secret when you want sessions to survive restarts; rotate it when you do not.
- **The login form carries no CSRF token.** Signing in is a POST without a form token; for a single-admin tool
  behind the limiter that is the documented trade-off. If the screens ever grow more than one account, add a
  pre-login token to `/login` first.

## The screens

### Sync health

![Sync health](screenshots/sync-health.png)

Per source (Lever, Gmail, Google Calendar, interview transcripts, candidate scores): the status, the last sync, what
landed in the last 24 hours ("new since yesterday"), whether the landed rows match the source's own count, and the
failed items. Everything is read from the database:

| Cell | Where it comes from |
|---|---|
| Status | **Failed items** when `dead_letter` has unresolved rows for the source (for scores, also `pipeline_state` rows marked failed); **Not connected** when nothing ever landed; **Slow** when the last sync is older than the source's limit; otherwise **Healthy**. |
| Last sync | `sync_state.last_success_at` (scores: the newest `pipeline_state` row for the re-score stage). |
| New since yesterday | `raw_records` fetched in the last 24 hours (scores: `scores` written in the last 24 hours). |
| Matches source count | Lever: the result of the last reconcile (`connectors.lever.reconcile`, run by "Run now" and stored in `pipeline_state`, stage `source_check`). Transcripts: the connector's file manifest against landed transcripts. Scores: every open search has scores. Gmail and Calendar have no connector yet; when one lands it stores its check the same way. |
| Cards | people (not deleted, not merged away), conversations (`interactions`), pairs waiting, failed items. |

**Run now** calls the existing function for the row: `run_sync` and `reconcile` for Lever, `ingest_dir` for transcripts,
`run_downstream` (all six pipeline stages) for scores. It runs on a background thread and the page refreshes itself
until it finishes; the outcome is shown at the top. A source with failures shows **See failures** instead: the
dead-letter rows with the error and the number of tries. Gmail and Calendar say plainly that there is no connector yet.

### Review queue

![Review queue](screenshots/review-queue.png)

The next `identity_review` pair, side by side: name, source, ID code, email, phone, current role (from accepted
extraction facts, else the person row, else the Lever headline), last contact. Under it, the likelihood the pipeline
scored and the reasons, worked out from the two records (same phone, same email, a known short form of a first name,
same company, dates that overlap) and where they differ.

| Button | What happens |
|---|---|
| Same person, merge | The two people are merged: the earlier ID survives, the other's source records and chunk tags move to it, `person_redirects` points the old ID at the survivor, the pair is marked approved. One `person.merge` audit row records everything needed to take it back. |
| Different people | The pair is marked rejected and audited. |
| Not sure, skip | The pair goes to the back of the line for this session and stays queued. |

A pair whose records are not linked to people yet cannot be merged ("run the pipeline first").

### Search & match

![Search and match](screenshots/search-match.png)

Pick an open search (the first one shows; the others are listed under the candidates). The candidates are the pipeline's
stored scores for that search, in the final rank after the hard rules (`rationale.rank`): the score, the four domain bars
(skills, experience, wants, what they said), the facts behind the score with the date and kind of the conversation they
came from, and the hard-rule flags (won't relocate, above range, missing must-have) or "No flags". Names are shown here
because this is for the recruiter; scoring itself never saw them.

The box is the existing hybrid search (`search.db.hybrid_search`: vector plus full text, fused by reciprocal rank
fusion). A question lists the people whose conversation pieces answer it best, each with the cited piece.

### People

![People](screenshots/people.png)

Find a person by name, email, phone or ID. A person's page lists every source record behind them, their current role,
and the merge history with **Undo merge**. A merge made here is undone exactly: identities, chunk tags and extractions go
back to where they were and the redirect is removed, in one transaction, with its own audit row. A merge the pipeline made
on its own did not record how to take it back, and the page says so instead of guessing. A merge cannot be undone while a
later merge sits on top of it; undo the later one first.

![A person](screenshots/person.png)

### Privacy requests

![Privacy requests](screenshots/privacy.png)

"Delete this person everywhere." Search for the person, open the confirmation (it lists what is stored for them, by table),
type their ID, and confirm.

![Confirm](screenshots/privacy-confirm.png)

The scope is built only from what is already linked to the person (their person rows and linked source records). Source
records with no person that carry one of their email addresses may be theirs, or a typo or a shared address: the
confirmation lists each, and nothing is deleted unless it is ticked. Someone else's linked records are never touched.

In one transaction the delete removes: the person and everyone merged into them, their source records, every document
they appear in with its chunks and vectors and interaction (other people's lines in those documents go too), their
extractions, scores, outcomes, profile vectors, brief, brief-run log, landed raw records, dead-letter rows, review pairs,
pipeline bookkeeping, and every audit-log line that names them. It then counts again with the same query and refuses to
commit unless every count is zero. The proof screen shows both counts side by side:

![Proof](screenshots/privacy-proof.png)

What stays: one receipt in the audit log with a one-way hash of the person's ID, the retired ID code (so the code is
never given to anyone else, see `identity/apply.py`) and the row counts. It holds no name, email, phone or message text.
Records that still exist in Lever, Gmail or the other source systems come back at the next sync; delete them there too.

## Checking the build against the approved designs

The designs are 1280x800 images. `scripts/seed_admin_screens.py --mode design` fills a scratch database with rows that read
exactly like the designs (the same people, counts, scores and dates; every number on the page still comes from rows), and
`scripts/capture_admin_screens.py` photographs the running app in a real, headed browser (under `xvfb-run` when there is no
display) and compares it with the image and with the design's own HTML rendered in the same browser:

```bash
python scripts/seed_admin_screens.py --server postgresql://.../postgres --database rcl_admin_design --mode design
DATABASE_URL=postgresql://.../rcl_admin_design RCL_ADMIN_PASSWORD=x rcl-admin &
xvfb-run -a python scripts/capture_admin_screens.py --url http://127.0.0.1:8800 --password x --out out \
    --compare-png DESIGN_IMAGES --compare-html DESIGN_HTML
```

The compared box is the left 1265 columns and top 785 rows (the images carry a scrollbar down the right edge and a grey
divider along the bottom). Result for this build, from that command:

<!-- diff:start -->
```
sync-health: vs design image  differs 3.37% of pixels, strongly (>32/255) 2.52%
sync-health: vs design HTML rendered here  differs 0.11% of pixels, strongly (>32/255) 0.10%
review-queue: vs design image  differs 7.42% of pixels, strongly (>32/255) 4.09%
review-queue: vs design HTML rendered here  differs 0.44% of pixels, strongly (>32/255) 0.42%
search-match: vs design image  differs 4.63% of pixels, strongly (>32/255) 3.49%
search-match: vs design HTML rendered here  differs 0.09% of pixels, strongly (>32/255) 0.09%
(baseline) sync-health: design HTML rendered here vs design image  differs 3.36%, strongly 2.51%
(baseline) review-queue: design HTML rendered here vs design image  differs 7.50%, strongly 4.18%
(baseline) search-match: design HTML rendered here vs design image  differs 4.72%, strongly 3.58%
```
<!-- diff:end -->

Reading it: the browser's fonts on the machine that took the screenshots are not the fonts the images were drawn with, so
the design's own HTML differs from its own image by the "baseline" lines. The build differs from the design HTML rendered
on the same machine by well under one percent. What is left is text that follows the data: the design shows "Checking" in
the count column of the scores row where the build says "Yes", and the review reasons say "Jon looks like a short form of
Jonathan" where the design says "is a known short form" (the nickname table does not list Jon).

`design-data-*.png` in `docs/screenshots/` are those three screens with the design-shaped rows. The other screenshots come
from the generated sample world, landed through the real Lever sync and transcript ingest and run through the whole
pipeline (`--mode world`).

## Tests

```bash
RCL_TEST_DATABASE_URL=postgresql://... python -m pytest -q tests/test_admin_*.py
```

- `test_admin_auth.py`: with no password every route answers 503; without a session every route redirects to sign-in; wrong
  and throttled passwords; the cookie is httponly and SameSite=Strict; forged, tampered and expired cookies; the form token.
- `test_admin_live.py` (Postgres): roles (recruiter reads and cannot write, admin writes, a rollback keeps the role); Sync
  health numbers follow the database; Run now for Lever, transcripts and scores; the review pair, reasons and decisions;
  merge then undo restores every table exactly; search ranking, flags, cites and the free-text box; people search; delete
  everywhere with the before and after counts (the OFF state: more than zero before, zero after, other people unchanged,
  all-or-nothing, the receipt names no one, a retired ID is not reused); names are HTML-escaped.
- `test_admin_world_live.py`: delete everywhere on a whole generated world after the real pipeline ran.
- `test_admin_pure.py`: the reasons text and the time and date formats, without a database.

The live tests skip, naming `RCL_TEST_DATABASE_URL`, when it is unset.
