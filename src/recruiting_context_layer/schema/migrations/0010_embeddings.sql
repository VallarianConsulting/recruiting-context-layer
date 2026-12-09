-- 0010: embeddings for hybrid search and two-tower matching.
--
-- The model is BAAI/bge-small-en-v1.5 (384 dimensions), run locally. 0005 sized the column for 1536;
-- nothing is embedded yet at this point in the history, so the column is re-typed (existing vectors, if
-- any, are cleared and re-created by embed_pending_chunks).
--
--   chunks.embedding        vector(384) + HNSW cosine index (the vector half of hybrid search)
--   chunks.embedding_model  which model wrote the vector
--   person_profiles         one row per person: the stripped profile text and its vector (the candidate tower)
--
-- Like 0005 this needs the pgvector extension; the whole file is a no-op where the extension is absent.
-- person_profiles follows the 0003 policy shape: admin everything, recruiter select/insert/update,
-- agent_readonly select only (a write by the agent role is refused at the database).

do $migration$
begin
    if not exists (select 1 from pg_extension where extname = 'vector') then
        raise notice '0010 skipped: pgvector is not installed';
        return;
    end if;

    drop index if exists chunks_embedding_idx;
    alter table chunks alter column embedding type vector(384) using null;
    alter table chunks add column if not exists embedding_model text;
    create index if not exists chunks_embedding_idx on chunks using hnsw (embedding vector_cosine_ops);

    create table if not exists person_profiles (
        person_id    uuid primary key references people(id) on delete cascade,
        profile_text text not null,
        embedding    vector(384),
        model        text not null,
        updated_at   timestamptz not null default now()
    );
    create index if not exists person_profiles_embedding_idx
        on person_profiles using hnsw (embedding vector_cosine_ops);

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

    grant all on person_profiles to admin;
    grant select, insert, update on person_profiles to recruiter;
    grant select on person_profiles to agent_readonly;
end
$migration$;
