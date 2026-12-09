-- M3: the identity review queue.
-- Middle-band Splink pairs (>= review_low, < high) land here instead of
-- merging or separating; recruiters approve or reject, every decision is
-- audited. Approved pairs feed the merge path (person_redirects +
-- audit_log); nothing in this table is ever deleted.

create table if not exists identity_review (
    id                  uuid primary key default gen_random_uuid(),
    record_a_source     text not null,
    record_a_id         text not null,
    record_b_source     text not null,
    record_b_id         text not null,
    score               numeric not null check (score >= 0 and score <= 1),
    proposed_person_id  uuid references people(id),
    state               text not null default 'queued'
                        check (state in ('queued', 'approved', 'rejected')),
    created_at          timestamptz not null default now(),
    reviewed_at         timestamptz,
    reviewed_by         text,
    unique (record_a_source, record_a_id, record_b_source, record_b_id)
);

create index if not exists identity_review_queued_idx on identity_review (created_at)
    where state = 'queued';

-- --------------------------------------------------------------------- RLS
-- Explicit policies, same style as 0003: admin has all; recruiter reads and
-- updates (approve/reject) but never inserts (the pipeline inserts as the
-- service/admin); agent_readonly only reads.

alter table identity_review enable row level security;
alter table identity_review force row level security;

create policy admin_all on identity_review for all to admin using (true) with check (true);

create policy recruiter_select on identity_review for select to recruiter using (true);
create policy recruiter_update on identity_review for update to recruiter using (true) with check (true);

create policy agent_readonly_select on identity_review for select to agent_readonly using (true);

-- Grants (this table post-dates the 0003 "all tables" grants, so they are
-- explicit here): admin all; recruiter select + update; agent_readonly select.
grant all on identity_review to admin;
grant select, update on identity_review to recruiter;
grant select on identity_review to agent_readonly;