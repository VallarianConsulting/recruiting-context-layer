-- 0001: no extensions required for the core schema.
--
-- Deliberately empty: the core tables use only built-in Postgres features
-- (gen_random_uuid, tsvector, jsonb) so the schema applies on any Postgres
-- 13+ including Supabase. pgvector lives in 0005_vector.sql so machines
-- without the extension can still run the core schema and its RLS tests.
select 1;