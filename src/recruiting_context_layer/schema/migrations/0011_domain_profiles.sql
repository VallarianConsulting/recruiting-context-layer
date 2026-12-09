-- 0011: one vector per matching domain on person_profiles.
--
-- 0010 stored one blended profile vector per person. Matching can also score four domains separately
-- (skills, experience, wants, evidence), each against its counterpart in the search, then blend the cosines
-- (docs/matching.md). Each domain gets its stripped text, a vector(384) from BAAI/bge-small-en-v1.5, and an
-- HNSW cosine index. The single `embedding` column stays: both scoring modes read the same table.
--
-- Row-level security is unchanged and re-asserted below: admin everything, recruiter select/insert/update,
-- agent_readonly select only (the new columns inherit the table's policies and grants, so an insert or an
-- update by the agent role is still refused at the database).
--
-- Like 0010 this needs the pgvector extension and is a no-op where it is absent.

do $migration$
begin
    if not exists (select 1 from pg_extension where extname = 'vector') then
        raise notice '0011 skipped: pgvector is not installed';
        return;
    end if;
    if to_regclass('public.person_profiles') is null then
        raise notice '0011 skipped: person_profiles does not exist (0010 was skipped)';
        return;
    end if;

    alter table person_profiles
        add column if not exists skills_text          text,
        add column if not exists skills_embedding     vector(384),
        add column if not exists experience_text      text,
        add column if not exists experience_embedding vector(384),
        add column if not exists wants_text           text,
        add column if not exists wants_embedding      vector(384),
        add column if not exists evidence_text        text,
        add column if not exists evidence_embedding   vector(384);

    create index if not exists person_profiles_skills_idx     on person_profiles using hnsw (skills_embedding vector_cosine_ops);
    create index if not exists person_profiles_experience_idx on person_profiles using hnsw (experience_embedding vector_cosine_ops);
    create index if not exists person_profiles_wants_idx      on person_profiles using hnsw (wants_embedding vector_cosine_ops);
    create index if not exists person_profiles_evidence_idx   on person_profiles using hnsw (evidence_embedding vector_cosine_ops);

    alter table person_profiles enable row level security;
    alter table person_profiles force row level security;

    drop policy if exists admin_all on person_profiles;
    drop policy if exists recruiter_select on person_profiles;
    drop policy if exists recruiter_insert on person_profiles;
    drop policy if exists recruiter_update on person_profiles;
    drop policy if exists agent_readonly_select on person_profiles;
    create policy admin_all on person_profiles for all to admin using (true) with check (true);
    create policy recruiter_select on person_profiles for select to recruiter using (true);
    create policy recruiter_insert on person_profiles for insert to recruiter with check (true);
    create policy recruiter_update on person_profiles for update to recruiter using (true) with check (true);
    create policy agent_readonly_select on person_profiles for select to agent_readonly using (true);

    revoke all on person_profiles from agent_readonly;
    grant all on person_profiles to admin;
    grant select, insert, update on person_profiles to recruiter;
    grant select on person_profiles to agent_readonly;
end
$migration$;
