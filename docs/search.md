# Hybrid search

Search over chunks combines two retrievers and fuses their rankings.

- Vector leg: pgvector cosine distance (`<=>`) on `chunks.embedding`, HNSW index `chunks_embedding_idx` (migration 0010).
- Full-text leg: Postgres `websearch_to_tsquery` over `chunks.content_tsv`, ranked with `ts_rank_cd`.
- Fusion: reciprocal rank fusion, `score(d) = sum over legs of 1 / (60 + rank)`; `search/rrf.py`. An item found by only one leg still scores; one found by both ranks higher.

Code: `src/recruiting_context_layer/search/`. SQL path: `search/db.py` (`hybrid_search`); an in-memory twin with the same fusion and filters: `search/memory.py`.

## Embeddings

`BAAI/bge-small-en-v1.5` (MIT, 384 dimensions) through sentence-transformers, run locally on CPU. It costs nothing per call. Chunks are embedded in batches of 16 or 32; `embed_pending_chunks(conn, embedder)` fills every resolved chunk that has no vector yet (new chunks, and chunks whose text changed, which the chunk writer clears). Install the model dependencies with `pip install sentence-transformers` (a CPU build of torch is enough); they are optional and imported lazily, so the rest of the package and the unit tests need no model.

Migration `0010_embeddings.sql` re-types `chunks.embedding` to `vector(384)`, records `embedding_model`, rebuilds the HNSW index, and adds `person_profiles` (stripped profile text and vector per person) with the same row-level-security shape as the core tables: `agent_readonly` can only read.

## Filters (always on)

- `person_id` (optional): `person_ids @> array[person]`. A merged person's old id follows `person_redirects` to the survivor.
- `search_id` (optional): chunks tagged with that search.
- Unresolved chunks (`resolved = false`) are never returned.
- Chunks that mention a soft-deleted person are never returned.

## Results cite chunks

Every `SearchHit` carries the chunk id, text, person ids, fused score, its rank in each leg and a `Citation` (chunk, document, interaction, source, thread, speaker, date, sequence). `rank_people(hits)` rolls chunk hits up to people by summing fused scores.

## MCP seam

`search/mcp.py` provides `HybridRetriever`, which implements the `Retriever` protocol in `mcp_server/retrieval.py` and returns the same `Hit` rows:

    build_server(retriever=HybridRetriever(SentenceTransformerEmbedder()))

It only issues `select`, so it runs as `agent_readonly`.

## Tests

`tests/test_search_rrf.py` (fusion math by hand), `tests/test_search_memory.py` (person filter, deleted person, unresolved chunks, citations, both legs), `tests/test_search_live.py` (the SQL path on Postgres; skips with the reason named when `RCL_TEST_DATABASE_URL` is unset). The unit tests use a tiny deterministic hashing embedder, so no model is downloaded.
