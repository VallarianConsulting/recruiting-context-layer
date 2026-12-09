-- 0005: pgvector for hybrid retrieval (M5).
--
-- Kept separate from the core schema so machines without the extension can
-- still apply 0001-0004 and run the core + RLS test suite. Where the
-- extension is unavailable the live test skips WITH the reason named; CI
-- runs pgvector/pgvector:pg17 so the whole chain is covered there.

create extension if not exists vector;

alter table chunks add column if not exists embedding vector(1536);

-- HNSW cosine index for the vector half of hybrid search (M5). The fts
-- half is the content_tsv GIN indexes from 0002; M5 fuses the two with
-- reciprocal rank fusion.
create index if not exists chunks_embedding_idx on chunks using hnsw (embedding vector_cosine_ops);