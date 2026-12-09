-- 0012: generated candidate briefs, client playbooks and the model run log (M6).
--
-- The MCP server already reads these two tables by name and key: candidate_briefs by person_id and
-- client_playbooks by search_id (mcp_server/server.py, get_candidate_brief / get_client_playbook). One row per
-- person or per search; a regeneration replaces it. `content` is the cited document as JSON, `rendered` the same
-- as markdown, `source_chunk_ids` every chunk id (or the search) a line cites.
--
-- Row-level security follows 0003: admin everything, recruiter select/insert/update, agent_readonly select only.
-- Nobody but admin can delete. Deleting a person everywhere (M7) removes their brief first (the foreign key
-- blocks a person delete that leaves a brief behind).

create table if not exists candidate_briefs (
    id                     uuid primary key default gen_random_uuid(),
    person_id              uuid not null unique references people(id),
    content                jsonb not null,
    rendered               text not null,
    source_chunk_ids       text[] not null default '{}',
    model                  text not null,
    prompt_tokens          integer not null default 0,
    completion_tokens      integer not null default 0,
    cost_usd               numeric not null default 0,
    reason                 text not null default 'manual',
    trigger_interaction_id uuid references interactions(id),
    generated_at           timestamptz not null default now()
);

create table if not exists client_playbooks (
    id                uuid primary key default gen_random_uuid(),
    search_id         uuid not null unique references searches(id),
    content           jsonb not null,
    rendered          text not null,
    source_chunk_ids  text[] not null default '{}',
    model             text not null,
    prompt_tokens     integer not null default 0,
    completion_tokens integer not null default 0,
    cost_usd          numeric not null default 0,
    reason            text not null default 'manual',
    generated_at      timestamptz not null default now()
);

-- One row per model run (kept even when a brief failed or was skipped by the spend cap): tokens and cost.
-- `subject_id` is a person id or a search id, by `kind`; no foreign key so a deleted person leaves no link.
create table if not exists brief_runs (
    id                bigint generated always as identity primary key,
    at                timestamptz not null default now(),
    kind              text not null check (kind in ('candidate_brief', 'client_playbook')),
    subject_id        uuid not null,
    model             text not null,
    prompt_tokens     integer not null default 0,
    completion_tokens integer not null default 0,
    cost_usd          numeric not null default 0,
    dropped_lines     integer not null default 0,
    reason            text not null default 'manual',
    status            text not null check (status in ('ok', 'failed', 'skipped')),
    detail            text
);

create index if not exists brief_runs_at_idx on brief_runs (at);

do $$
declare t text;
begin
    foreach t in array array['candidate_briefs', 'client_playbooks', 'brief_runs'] loop
        execute format('alter table %I enable row level security', t);
        execute format('alter table %I force row level security', t);
        execute format('drop policy if exists admin_all on %I', t);
        execute format('drop policy if exists recruiter_select on %I', t);
        execute format('drop policy if exists recruiter_insert on %I', t);
        execute format('drop policy if exists recruiter_update on %I', t);
        execute format('drop policy if exists agent_readonly_select on %I', t);
        execute format('create policy admin_all on %I for all to admin using (true) with check (true)', t);
        execute format('create policy recruiter_select on %I for select to recruiter using (true)', t);
        execute format('create policy recruiter_insert on %I for insert to recruiter with check (true)', t);
        execute format('create policy recruiter_update on %I for update to recruiter using (true) with check (true)', t);
        execute format('create policy agent_readonly_select on %I for select to agent_readonly using (true)', t);
        execute format('revoke all on %I from agent_readonly', t);
        execute format('grant all on %I to admin', t);
        execute format('grant select, insert, update on %I to recruiter', t);
        execute format('grant select on %I to agent_readonly', t);
    end loop;
end
$$;

grant usage, select on all sequences in schema public to admin, recruiter;
