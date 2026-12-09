-- 0007: the sync landing zone shared by every M2 connector (Lever, transcripts, later Gmail/Calendar).
--
--   raw_records  untouched copy of every source record, with provenance. One row per
--                (source, source_record_id); a re-fetch updates it in place (payload_hash
--                tells a real change from a re-delivery). A delete at the source sets
--                deleted_at, it never removes the row.
--   sync_state   one bookmark per source (cursor and/or watermark). A connector advances it
--                in the SAME transaction that stores the records it covers, so a crash can
--                never leave the bookmark ahead of the data.
--   dead_letter  records that failed to land after retries, kept for replay.
--
-- Plus two small changes to the core tables the connectors need:
--   identities.source also allows 'meet' (Google Meet transcripts).
--   documents gets a unique (source, source_record_id) so a re-ingest updates, never duplicates.

create table if not exists raw_records (
    id               uuid primary key default gen_random_uuid(),
    source           text not null,
    source_record_id text not null,
    record_type      text not null,
    payload          jsonb not null,
    payload_hash     text not null,
    source_updated_at timestamptz,
    fetched_at       timestamptz not null default now(),
    deleted_at       timestamptz,
    unique (source, source_record_id, record_type)
);

create table if not exists sync_state (
    source           text primary key,
    cursor           text,
    watermark        timestamptz,
    last_success_at  timestamptz,
    records_seen     bigint not null default 0,
    updated_at       timestamptz not null default now()
);

create table if not exists dead_letter (
    id               uuid primary key default gen_random_uuid(),
    source           text not null,
    source_record_id text,
    payload          jsonb,
    error            text not null,
    attempts         integer not null default 1,
    created_at       timestamptz not null default now(),
    resolved_at      timestamptz
);

alter table identities drop constraint if exists identities_source_check;
alter table identities add constraint identities_source_check check (source in
    ('lever', 'gmail', 'calendar', 'meet', 'zoom', 'corecruit', 'manual'));

create unique index if not exists documents_source_record_uniq
    on documents (source, source_record_id) where source_record_id is not null;

-- RLS: same contract as 0003. Raw payloads are the unfiltered source copy, so agent_readonly
-- gets NO access here (agents read the normalized tables); recruiters read only; admin all.
alter table raw_records enable row level security;  alter table raw_records force row level security;
alter table sync_state  enable row level security;  alter table sync_state  force row level security;
alter table dead_letter enable row level security;  alter table dead_letter force row level security;

create policy admin_all on raw_records for all to admin using (true) with check (true);
create policy admin_all on sync_state  for all to admin using (true) with check (true);
create policy admin_all on dead_letter for all to admin using (true) with check (true);
create policy recruiter_select on raw_records for select to recruiter using (true);
create policy recruiter_select on sync_state  for select to recruiter using (true);
create policy recruiter_select on dead_letter for select to recruiter using (true);

revoke all on raw_records, sync_state, dead_letter from agent_readonly;
grant all on raw_records, sync_state, dead_letter to admin;
revoke insert, update, delete on raw_records, sync_state, dead_letter from recruiter;
grant select on raw_records, sync_state, dead_letter to recruiter;
