-- Setup script for weather_embeddings table
-- Run manually in Lakebase before running notebooks/ingest_weather_embeddings.py
--
-- Assumes weather_documents already exists (Part 1 — harvest) with at least:
--   id TEXT PRIMARY KEY, location TEXT, source_type TEXT, headline TEXT,
--   narrative_text TEXT, issued_at TIMESTAMPTZ, payload JSONB, synced_at TIMESTAMPTZ
--
-- Mirrors sql/03_setup_chunk_embeddings_table.sql from the ticker_news pipeline,
-- using the same model (sentence-transformers/all-MiniLM-L6-v2 -> 384 dims) so
-- both pipelines stay compatible with the same <=> distance-operator convention.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS weather_embeddings (
    id           TEXT PRIMARY KEY,                 -- {document_id}_{chunk_index}
    document_id  TEXT NOT NULL
                     REFERENCES weather_documents(id) ON DELETE CASCADE,
    chunk_index  INT NOT NULL,
    chunk_text   TEXT NOT NULL,
    embedding    VECTOR(384) NOT NULL,
    model_name   TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- HNSW index for fast cosine similarity search (same op class as ticker_news_embeddings)
CREATE INDEX IF NOT EXISTS idx_weather_embeddings_embedding
ON weather_embeddings
USING hnsw (embedding vector_cosine_ops);

-- Speeds up the "which documents are already embedded" dedup query in the ingest script
CREATE INDEX IF NOT EXISTS idx_weather_embeddings_document_id
ON weather_embeddings (document_id);

-- Verify
SELECT table_name, column_name, data_type, udt_name
FROM information_schema.columns
WHERE table_name = 'weather_embeddings'
ORDER BY ordinal_position;
