-- 0013: bookkeeping for the automatic downstream pipeline (docs/pipeline.md).
--
-- One row per unit of work a pipeline stage has finished: (stage, key) -> signature, where the signature is a
-- hash of everything the stage's output depends on. A stage re-does a unit only when its current signature
-- differs from the stored one, which is what makes every stage idempotent and cheap to re-run.
--
--   stage       chunk | extract | profile | rescore
--   key         document id, "<person id>|<thread id>", person id, search id
--   status      'ok', or 'failed' when the model answer was refused after retries (the unit is not retried
--               until its inputs change, so a bad thread does not cost a model call on every run)
--
-- Operational data, not business data: admin everything, recruiter read-only, agent_readonly no access.

create table if not exists pipeline_state (
    stage       text not null,
    key         text not null,
    signature   text not null,
    status      text not null default 'ok' check (status in ('ok', 'failed')),
    detail      text,
    updated_at  timestamptz not null default now(),
    primary key (stage, key)
);

create index if not exists pipeline_state_updated_idx on pipeline_state (stage, updated_at);

alter table pipeline_state enable row level security;
alter table pipeline_state force row level security;

drop policy if exists admin_all on pipeline_state;
drop policy if exists recruiter_select on pipeline_state;
create policy admin_all on pipeline_state for all to admin using (true) with check (true);
create policy recruiter_select on pipeline_state for select to recruiter using (true);

revoke all on pipeline_state from agent_readonly;
grant all on pipeline_state to admin;
revoke insert, update, delete on pipeline_state from recruiter;
grant select on pipeline_state to recruiter;
