-- 0002: core tables for the context layer.
--
-- Covers the M1 spec list: people, identities, companies, searches,
-- interactions, documents, chunks, extractions, scores, outcomes, audit log.
-- Portability: plain Postgres 13+ / Supabase. No Supabase-only constructs;
-- the three application roles (admin, recruiter, agent_readonly) are created
-- in 0003_rls.sql.

-- ---------------------------------------------------------------- companies
create table if not exists companies (
    id             uuid primary key default gen_random_uuid(),
    name           text not null unique,
    domain         text,
    industry       text,
    city           text,
    country        text,
    employee_count integer,
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now()
);

-- -------------------------------------------------------------------- people
-- A RESOLVED person (M3 output). `deleted_at` supports the M7
-- "delete this person everywhere" flow: rows are soft-deleted here and the
-- hard-delete runbook (M7) proves the person is gone.
--
-- Permanent identity (spec, cross-cutting): every person gets a UUID plus a
-- readable code (C-004217) at first sight. Codes are unique and never
-- reused. A merge keeps the surviving ID and the old ID redirects via
-- person_redirects below; a split mints a new ID. Every such change is
-- written to audit_log (append-only, below).
create table if not exists people (
    id                  uuid primary key default gen_random_uuid(),
    id_code             text not null unique
                        check (id_code ~ '^C-[0-9]{6}$'),
    kind                text not null default 'candidate'
                        check (kind in ('candidate', 'staff', 'client_contact')),
    display_name        text not null,
    legal_name          text,
    primary_email       text,
    phone               text,
    location_city       text,
    location_region     text,
    location_country    text,
    current_title       text,
    current_company_id  uuid references companies(id),
    deleted_at          timestamptz,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now()
);

create index if not exists people_primary_email_idx on people (lower(primary_email));
create index if not exists people_deleted_idx on people (deleted_at) where deleted_at is not null;

-- ---------------------------------------------------------- person_redirects
-- "A merge keeps the surviving ID, and the old ID permanently redirects to
-- it." Written by the merge tooling (M3) together with the audit_log entry;
-- rows are permanent - a redirect is never removed, so an old ID never comes
-- back to life and IDs are never reused.
create table if not exists person_redirects (
    old_person_id   uuid primary key references people(id),
    new_person_id   uuid not null references people(id),
    created_at      timestamptz not null default now(),
    check (old_person_id <> new_person_id)
);

create index if not exists person_redirects_new_idx on person_redirects (new_person_id);

-- ---------------------------------------------------------------- identities
-- A raw per-source observation about a person: one Lever candidate record,
-- one Gmail message participant, one Calendar attendee, one transcript
-- speaker. `person_id` is null until M3 identity resolution links it.
create table if not exists identities (
    id               uuid primary key default gen_random_uuid(),
    person_id        uuid references people(id),
    source           text not null check (source in
                     ('lever', 'gmail', 'calendar', 'zoom', 'corecruit', 'manual')),
    source_record_id text not null,
    kind             text not null check (kind in
                     ('candidate_record', 'message_participant', 'event_attendee',
                      'transcript_speaker', 'manual')),
    email            text,
    phone            text,
    linkedin_url     text,
    display_name     text,
    occurred_at      timestamptz,
    raw              jsonb not null default '{}'::jsonb,
    created_at       timestamptz not null default now(),
    updated_at       timestamptz not null default now(),
    unique (source, source_record_id)
);

create index if not exists identities_person_idx on identities (person_id);
create index if not exists identities_email_idx on identities (lower(email));
create index if not exists identities_unresolved_idx on identities (source) where person_id is null;

-- ------------------------------------------------------------------ searches
create table if not exists searches (
    id             uuid primary key default gen_random_uuid(),
    company_id     uuid not null references companies(id),
    role_title     text not null,
    status         text not null check (status in ('open', 'filled', 'cancelled')),
    opened_at      timestamptz,
    closed_at      timestamptz,
    lead_recruiter text,
    notes          text,
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now()
);

create index if not exists searches_company_idx on searches (company_id);
create index if not exists searches_status_idx on searches (status);

-- -------------------------------------------------------------- interactions
-- One row per thing that happened: an email, a meeting, a transcript, a note.
create table if not exists interactions (
    id               uuid primary key default gen_random_uuid(),
    kind             text not null check (kind in ('email', 'meeting', 'transcript', 'call_note')),
    search_id        uuid references searches(id),
    occurred_at      timestamptz not null,
    subject          text,
    participants     jsonb not null default '[]'::jsonb,
    source           text not null,
    source_record_id text not null,
    created_at       timestamptz not null default now(),
    unique (source, source_record_id)
);

create index if not exists interactions_search_idx on interactions (search_id);
create index if not exists interactions_occurred_idx on interactions (occurred_at);

-- ----------------------------------------------------------------- documents
-- The importable content of an interaction (email body, transcript file).
-- `content_tsv` is the Postgres full-text-search half of hybrid retrieval.
create table if not exists documents (
    id               uuid primary key default gen_random_uuid(),
    interaction_id   uuid references interactions(id),
    source           text not null,
    source_record_id text,
    format           text not null check (format in ('plain', 'vtt', 'json')),
    title            text,
    content          text not null,
    content_tsv      tsvector generated always as (to_tsvector('english', coalesce(content, ''))) stored,
    occurred_at      timestamptz,
    created_at       timestamptz not null default now()
);

create index if not exists documents_tsv_idx on documents using gin (content_tsv);
create index if not exists documents_interaction_idx on documents (interaction_id);
create unique index if not exists documents_source_record_idx
    on documents (source, source_record_id) where source_record_id is not null;

-- -------------------------------------------------------------------- chunks
-- Retrieval units of a document. The embedding column arrives with pgvector
-- in 0005_vector.sql (M5 hybrid search).
create table if not exists chunks (
    id          uuid primary key default gen_random_uuid(),
    document_id uuid not null references documents(id) on delete cascade,
    seq         integer not null,
    content     text not null,
    content_tsv tsvector generated always as (to_tsvector('english', coalesce(content, ''))) stored,
    token_count integer,
    created_at  timestamptz not null default now(),
    unique (document_id, seq)
);

create index if not exists chunks_tsv_idx on chunks using gin (content_tsv);

-- ---------------------------------------------------------------- extractions
-- M4 structured extraction: one row per (document, field). Every extraction
-- carries its source chunk and a confidence; low confidence goes to the
-- review queue (review_state).
create table if not exists extractions (
    id           uuid primary key default gen_random_uuid(),
    document_id  uuid not null references documents(id) on delete cascade,
    chunk_id     uuid references chunks(id) on delete set null,
    person_id    uuid references people(id),
    search_id    uuid references searches(id),
    field        text not null,
    value        jsonb not null,
    confidence   numeric(4,3) check (confidence >= 0 and confidence <= 1),
    review_state text not null default 'auto'
                 check (review_state in ('auto', 'queued', 'approved', 'rejected')),
    created_at   timestamptz not null default now()
);

create index if not exists extractions_document_idx on extractions (document_id);
create index if not exists extractions_field_idx on extractions (field);
create index if not exists extractions_review_idx on extractions (review_state)
    where review_state = 'queued';

-- -------------------------------------------------------------------- scores
create table if not exists scores (
    id            uuid primary key default gen_random_uuid(),
    person_id     uuid not null references people(id),
    search_id     uuid not null references searches(id),
    score         numeric not null check (score >= 0 and score <= 100),
    model_version text not null,
    rationale     jsonb,
    scored_at     timestamptz not null default now(),
    unique (person_id, search_id, model_version)
);

create index if not exists scores_person_idx on scores (person_id);

-- ------------------------------------------------------------------ outcomes
-- The learning loop (M6): did a high score predict a placement?
create table if not exists outcomes (
    id          uuid primary key default gen_random_uuid(),
    person_id   uuid not null references people(id),
    search_id   uuid not null references searches(id),
    outcome     text not null check (outcome in
                ('placed', 'rejected', 'withdrew', 'declined_offer', 'no_decision')),
    occurred_at timestamptz,
    note        text,
    created_at  timestamptz not null default now()
);

create index if not exists outcomes_search_idx on outcomes (search_id);
create index if not exists outcomes_person_idx on outcomes (person_id);

-- ----------------------------------------------------------------- audit log
-- Append-only trail for merges, splits and deletions (M3 reversibility, M7
-- deletion proof). No UPDATE or DELETE policy exists for any role (0003).
create table if not exists audit_log (
    id          bigint generated always as identity primary key,
    at          timestamptz not null default now(),
    actor       text not null,
    action      text not null,
    entity_type text not null,
    entity_id   text,
    before      jsonb,
    after       jsonb,
    reversible  boolean not null default true
);

create index if not exists audit_entity_idx on audit_log (entity_type, entity_id);
create index if not exists audit_at_idx on audit_log (at);