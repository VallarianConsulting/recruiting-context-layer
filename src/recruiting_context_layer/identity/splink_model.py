"""The Splink scorer: probabilistic scores for records the deterministic
rules could not link.

Rows carry the canonicalised first name, the surname, the primary email and
its local part, and the normalised phone. Parameters are trained unsupervised
on the run's own data: u from a seeded random sample, then EM with the prior
pinned (an unpinned prior drifts wildly on this data and inflates every
score).

Blocking is deliberately tight — the union of three keys, none of which may
be empty:

- email local part (records without an email get a unique sentinel, so they
  never block against each other — an empty-string block would put every
  email-less record in one giant block),
- surname + canonical-first-name initial (nicknames canonicalise first, so
  "Bob Smith" and "Robert Smith" share a key; blocking on the derived column
  keeps `surname` itself out of the blocking rules, which lets EM train its
  m values),
- phone (same sentinel trick).

At spec scale this yields ~1M blocked pairs instead of ~14M — inside the
account's 6G cap with room to spare. u-sampling and EM are both bounded
(max_pairs) and seeded/deterministic; DuckDB gets an explicit memory limit
so it spills to disk instead of being OOM-killed; predictions are filtered
in-database to pairs at or above the review floor; and the filtered tail is
materialised as one Arrow table, the DuckDB state released, and the pairs
handed back as a lazy generator over compact numpy columns — a 3M-pair tail
never exists as 3M Python tuples. DuckDB spills to a disk-backed temp
directory (never tmpfs, which is RAM) under an explicit memory limit, and a
sanity limit turns a pathological tail into a loud failure instead of a
silent OOM kill.

Training needs data: EM on a handful of records underflows. Unit tests inject
their own scorer for the band logic; this module is for real worlds (the
SMALL scale is ~1,000 records, the spec scale ~50,000) and refuses to run
below MIN_TRAINING_RECORDS rather than pretend to score.
"""

from __future__ import annotations

import gc
import os
import tempfile
import zlib

MIN_TRAINING_RECORDS = 200
EM_MAX_PAIRS = 1_000_000
U_SAMPLE_MAX_PAIRS = 1_000_000
# fixed so every run trains identical parameters (deterministic resolution)
TRAINING_SEED = 42
# sanity guard on the scored tail: tight blocking keeps pairs >= the review
# floor in the low hundreds of thousands at spec scale, not millions
MAX_SCORED_PAIRS = 5_000_000
DUCKDB_MEMORY_LIMIT = "2GB"
# Pairs below this score stay separate and need no action; the scorer does
# not return them. resolve_records' default review_low matches this floor —
# a pipeline configured with a lower review_low needs a scorer without it.
SCORER_MIN_SCORE = 0.5


def _sentinel(unique_id: int) -> str:
    """Unique per record: equality-blocking never pairs sentinels."""
    return f"__no_value__{unique_id}"


def _missing_value_sentinel(record_key: str) -> str:
    """Per-record sentinel for a missing comparison value.

    Splink's NullLevel only fires on SQL NULL — an empty string falls
    through to the exact-match levels, so two records that both lack an
    email would score as an exact email match. A per-record sentinel (from
    a stable CRC of the record key, so runs stay deterministic) makes a
    missing value compare as "no evidence" instead of "perfect match".
    """
    return f"__ne__{zlib.crc32(record_key.encode('utf-8')) & 0xFFFFFFFF:08x}"


def splink_scorer(records, uf=None):
    """Return [(key_a, key_b, match_probability), ...] for pairs at or above
    the review floor (see SCORER_MIN_SCORE)."""
    from splink import Linker, SettingsCreator, block_on
    from splink.internals.comparison_library import (
        EmailComparison,
        NameComparison,
    )
    from splink.internals.duckdb import database_api as duckdb_api

    from .nicknames import canonicalise_first_name
    from .records import norm_email, norm_phone

    if len(records) < MIN_TRAINING_RECORDS:
        raise ValueError(
            f"Splink training needs at least {MIN_TRAINING_RECORDS} records "
            f"(got {len(records)}); inject a scorer for unit-scale runs"
        )

    rows = []
    for i, r in enumerate(records, start=1):
        record_key = f"{r.source}|{r.source_record_id}"
        missing = _missing_value_sentinel(record_key)
        email = norm_email(r.emails[0]) if r.emails else None
        email_local = email.split("@")[0] if email else ""
        phone = norm_phone(r.phone) or ""
        first = canonicalise_first_name(r.first_name)
        surname = r.surname
        rows.append({
            "unique_id": i,
            "source": r.source,
            "record_key": record_key,
            # comparison columns: missing values get per-record sentinels,
            # never "" (empty strings would compare as exact matches)
            "first_name": first or missing,
            "surname": surname or missing,
            "email": email or missing,
            # tight blocking keys — never empty (empty would block everything
            # without that value into one giant block)
            "email_local_nb": email_local or _sentinel(i),
            "surname_initial": (surname + first[:1]) if surname else _sentinel(i),
            "phone_nb": phone or _sentinel(i),
        })

    api = duckdb_api.DuckDBAPI()
    # stay inside the account's memory cap: DuckDB spills past this limit.
    # On hosts where the temp dir is RAM-backed (tmpfs), spilling there
    # would defeat the limit — point RCL_DUCKDB_SPILL_DIR at a disk-backed
    # root (the backend's spec-scale runs do). The default is fine on CI
    # and other ephemeral runners, which have no standing memory cap.
    spill_root = os.environ.get("RCL_DUCKDB_SPILL_DIR") or tempfile.gettempdir()
    spill_dir = os.path.join(spill_root, f"rcl-duckdb-spill-{os.getpid()}")
    os.makedirs(spill_dir, exist_ok=True)
    api.duckdb_con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
    api.duckdb_con.execute(f"SET temp_directory='{spill_dir}'")
    # single-threaded aggregation: floating-point addition is not
    # associative, and parallel aggregation order varied run to run,
    # flipping pairs that sat exactly on a band boundary. One thread
    # fixes the order — reruns are bit-identical, as the ticket requires.
    api.duckdb_con.execute("SET threads TO 1")
    sdf = api.register(rows)
    name_block = block_on("surname_initial")
    settings = SettingsCreator(
        link_type="link_only",
        unique_id_column_name="unique_id",
        source_dataset_column_name="source",
        comparisons=[
            EmailComparison("email"),
            NameComparison("first_name"),
            NameComparison("surname"),
        ],
        blocking_rules_to_generate_predictions=[
            block_on("email_local_nb"),
            name_block,
            block_on("phone_nb"),
        ],
        probability_two_random_records_match=0.0001,
    )
    linker = Linker(sdf, settings)
    # Train u (the random-pair comparison frequencies) first: seeded, so every
    # run trains identical parameters, and bounded by max_pairs, so memory
    # stays flat. Without this the u values sit at defaults and the m/u ratios
    # in EM go incoherent.
    linker.training.estimate_u_using_random_sampling(
        max_pairs=U_SAMPLE_MAX_PAIRS, seed=TRAINING_SEED,
    )
    # EM with the prior pinned: unpinned, the prior drifts by whole tenths per
    # iteration on this data and inflates every score; 0.0001 is the right
    # order of magnitude for the global prior (true pairs / C(n, 2)).
    linker.training.estimate_parameters_using_expectation_maximisation(
        name_block,
        fix_probability_two_random_records_match=True,
        max_pairs=EM_MAX_PAIRS,
    )
    prediction = linker.inference.predict()
    relation = prediction.as_duckdbpyrelation()
    tail = (
        relation
        .filter(f"match_probability >= {SCORER_MIN_SCORE}")
        .project("unique_id_l, unique_id_r, match_probability")
    )

    by_uid = {row["unique_id"]: row["record_key"] for row in rows}
    # Arrow form is ~10x more compact than Python tuples; the guard turns a
    # pathological tail into a loud failure instead of an OOM kill.
    tail_table = tail.to_arrow_table()
    if tail_table.num_rows > MAX_SCORED_PAIRS:
        raise RuntimeError(
            f"scored tail is {tail_table.num_rows} pairs — a trained model "
            f"keeps this small; check the comparisons/blocking/thresholds"
        )
    # predict() leaves the blocked-pair table resident in DuckDB. The arrow
    # table is materialised above; drop every reference to the database and
    # collect before the Python-side iteration — otherwise both are alive at
    # once and the process gets OOM-killed inside the account's cap.
    del relation, tail, prediction
    api.duckdb_con.close()
    gc.collect()

    import numpy as np
    uid_l = tail_table.column(0).to_numpy()
    uid_r = tail_table.column(1).to_numpy()
    prob = tail_table.column(2).to_numpy()
    del tail_table
    gc.collect()

    def _scored_pairs():
        # lazy: one tuple at a time, none retained — a 3M-pair tail costs
        # ~72MB of numpy, not ~1.3GB of tuples
        for a, b, p in zip(uid_l, uid_r, prob):
            ka = by_uid[int(a)].split("|", 1)
            kb = by_uid[int(b)].split("|", 1)
            yield ((ka[0], ka[1]), (kb[0], kb[1]), float(p))

    return _scored_pairs()