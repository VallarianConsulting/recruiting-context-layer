-- 0008: person/source/thread/date/search tags on chunks (M4 chunking groundwork).
--
-- Every chunk carries who it is about BEFORE it is indexed, so person-scoped
-- search can filter on person_ids and two candidates can never blur.
--   person_ids  uuid[]   people the chunk is about; empty until identity
--                        resolution (M3) links the speakers/participants.
--   resolved    boolean  true only when EVERY speaker/participant in the chunk
--                        maps to a person_id. Person search requires it.
-- Existing rows get person_ids '{}' and resolved false, so untagged chunks are
-- excluded from person search rather than guessed at.
--
-- RLS: chunks already has its policies in 0003 (agent_readonly is select-only).
-- This migration adds columns and an index only: no policy, no grant.

alter table chunks add column if not exists source     text;
alter table chunks add column if not exists thread_id  text;
alter table chunks add column if not exists occurred_at timestamptz;
alter table chunks add column if not exists search_id  uuid references searches(id);
alter table chunks add column if not exists speaker    text;
alter table chunks add column if not exists person_ids uuid[] not null default '{}';
alter table chunks add column if not exists resolved   boolean not null default false;

create index if not exists chunks_person_ids_idx on chunks using gin (person_ids);
