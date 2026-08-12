"""
Ingest Weather Documents -> Vector Embeddings (Lakebase)

Part 2 of the Weather Intelligence homework. Mirrors the pattern in
notebooks/ingest_ticker_news_embeddings.py (the ticker_news_chunk_embeddings
step specifically), but:

  - written as a plain, script-runnable Python module (no dbutils / notebook
    magic required) using psycopg2 directly via lakebase.get_connection()
  - NOT using spark.write.jdbc anywhere (per assignment instructions, JDBC
    writes are not reliable against this Lakebase instance)
  - reads from weather_documents (Part 1 output) instead of
    ticker_news_documents, and writes to weather_embeddings instead of
    ticker_news_chunk_embeddings

Prerequisites (run once, manually, in the Lakebase SQL editor):
  - Part 1 must have populated weather_documents
  - sql/05_setup_weather_embeddings_table.sql must have been run

Usage:
    python notebooks/ingest_weather_embeddings.py
    python notebooks/ingest_weather_embeddings.py --batch-size 64 --limit 500
"""

from __future__ import annotations

import argparse
import logging
import os
from datetime import datetime, timezone

from psycopg2.extras import execute_values
from sentence_transformers import SentenceTransformer

import lakebase

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("ingest-weather-embeddings")

# ---------------------------------------------------------------------------
# Config — same conventions as ingest_ticker_news_embeddings.py, overridable
# via env vars so this can run unmodified as a scheduled Databricks Job.
# ---------------------------------------------------------------------------
DOCUMENTS_TABLE = os.environ.get("WEATHER_DOCUMENTS_TABLE", "weather_documents")
EMBEDDINGS_TABLE = os.environ.get("WEATHER_EMBEDDINGS_TABLE", "weather_embeddings")
EMBEDDING_MODEL_NAME = os.environ.get(
    "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
)
EMBEDDING_DIM = 384  # must match VECTOR(384) in sql/05_setup_weather_embeddings_table.sql

# NWS narrative text (forecast periods, alert description+instruction) is
# usually short — a few hundred chars. Chunking mainly matters when we
# concatenate alert description + instruction into one narrative_text blob
# that runs long. Same sliding-window params as the news pipeline for
# consistency; most weather docs will end up as exactly one chunk.
CHUNK_SIZE = int(os.environ.get("WEATHER_CHUNK_SIZE", "800"))
CHUNK_OVERLAP = int(os.environ.get("WEATHER_CHUNK_OVERLAP", "100"))

DEFAULT_BATCH_SIZE = 32


# ---------------------------------------------------------------------------
# Chunking — plain sliding window over characters, same approach as the
# ticker_news pipeline's article-body chunker.
# ---------------------------------------------------------------------------
def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    step = chunk_size - overlap
    for start in range(0, len(text), step):
        piece = text[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        if start + chunk_size >= len(text):
            break
    return chunks


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------
def fetch_unembedded_documents(limit: int | None = None) -> list[dict]:
    """
    Documents in weather_documents with no matching row in weather_embeddings
    yet. This is the dedup boundary: re-running this script is a no-op for
    documents already embedded, and only processes newly synced ones.
    """
    sql = f"""
        SELECT d.id, d.location, d.source_type, d.headline, d.narrative_text
        FROM {DOCUMENTS_TABLE} d
        LEFT JOIN {EMBEDDINGS_TABLE} e ON e.document_id = d.id
        WHERE e.document_id IS NULL
          AND d.narrative_text IS NOT NULL
          AND d.narrative_text <> ''
        ORDER BY d.synced_at DESC
    """
    if limit:
        sql += " LIMIT %s"
        return lakebase.run_query(sql, (limit,))
    return lakebase.run_query(sql)


def insert_embeddings(rows: list[tuple]) -> int:
    """
    Batch insert via execute_values. Embedding is passed as a pgvector text
    literal ('[0.1,0.2,...]') and cast with %s::vector — psycopg2 doesn't need
    a special adapter registered for this, the cast happens server-side.
    ON CONFLICT (id) DO NOTHING makes this idempotent even if the same batch
    were re-submitted (defense in depth on top of the dedup query above).
    """
    if not rows:
        return 0

    sql = f"""
        INSERT INTO {EMBEDDINGS_TABLE}
            (id, document_id, chunk_index, chunk_text, embedding, model_name, created_at)
        VALUES %s
        ON CONFLICT (id) DO NOTHING
    """
    template = "(%s, %s, %s, %s, %s::vector, %s, %s)"

    with lakebase.get_connection() as conn:
        with conn.cursor() as cur:
            execute_values(cur, sql, rows, template=template, page_size=DEFAULT_BATCH_SIZE)
            conn.commit()
            return cur.rowcount


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def run(batch_size: int = DEFAULT_BATCH_SIZE, limit: int | None = None) -> None:
    logger.info("Fetching unembedded documents from %s...", DOCUMENTS_TABLE)
    documents = fetch_unembedded_documents(limit=limit)
    logger.info("Found %d unembedded document(s)", len(documents))

    if not documents:
        logger.info("Nothing to do.")
        return

    logger.info("Chunking narrative_text (chunk_size=%d, overlap=%d)...", CHUNK_SIZE, CHUNK_OVERLAP)
    chunk_rows: list[tuple[str, str, int, str]] = []  # (document_id, headline, chunk_index, chunk_text)
    for doc in documents:
        chunks = chunk_text(doc["narrative_text"])
        for idx, chunk in enumerate(chunks):
            chunk_rows.append((doc["id"], doc.get("headline") or "", idx, chunk))

    logger.info("Produced %d chunk(s) across %d document(s)", len(chunk_rows), len(documents))
    if not chunk_rows:
        logger.info("All documents had empty narrative_text after chunking. Nothing to embed.")
        return

    logger.info("Loading embedding model %s...", EMBEDDING_MODEL_NAME)
    model = SentenceTransformer(EMBEDDING_MODEL_NAME)
    actual_dim = model.get_sentence_embedding_dimension()
    if actual_dim != EMBEDDING_DIM:
        raise ValueError(
            f"Model {EMBEDDING_MODEL_NAME!r} emits {actual_dim}-dim vectors, but "
            f"weather_embeddings.embedding is VECTOR({EMBEDDING_DIM}). Update "
            f"sql/05_setup_weather_embeddings_table.sql to match before proceeding."
        )

    logger.info("Embedding %d chunks in batches of %d...", len(chunk_rows), batch_size)
    texts = [row[3] for row in chunk_rows]
    vectors = model.encode(texts, batch_size=batch_size, show_progress_bar=False)

    now = datetime.now(timezone.utc)
    insert_rows = []
    for (document_id, _headline, chunk_index, chunk_text_value), vector in zip(chunk_rows, vectors):
        row_id = f"{document_id}_{chunk_index}"
        vector_literal = "[" + ",".join(f"{v:.8f}" for v in vector.tolist()) + "]"
        insert_rows.append(
            (row_id, document_id, chunk_index, chunk_text_value, vector_literal, EMBEDDING_MODEL_NAME, now)
        )

    logger.info("Writing %d embedding row(s) to %s...", len(insert_rows), EMBEDDINGS_TABLE)
    inserted = insert_embeddings(insert_rows)
    logger.info(
        "Done. %d row(s) inserted (%d skipped as already-existing via ON CONFLICT).",
        inserted,
        len(insert_rows) - inserted,
    )


def main():
    parser = argparse.ArgumentParser(description="Embed weather_documents into weather_embeddings")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--limit", type=int, default=None, help="Cap on number of documents to process")
    args = parser.parse_args()

    run(batch_size=args.batch_size, limit=args.limit)


if __name__ == "__main__":
    main()
