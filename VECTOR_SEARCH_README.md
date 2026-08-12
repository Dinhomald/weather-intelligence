# Vector Search for News Documents

## Overview

This application now includes a vector-based semantic search feature that allows users to find relevant news articles using natural language queries. The search uses sentence embeddings and pgvector for fast similarity search.

## Features Added

### 1. Vector Search Endpoint
* **Route**: `POST /api/search`
* **Functionality**: Encodes user queries into 384-dimensional vectors and finds the most similar news articles using cosine similarity
* **Features**:
  - Natural language search queries
  - Optional ticker filtering
  - Configurable number of results (top_k)
  - Similarity scores for each result

### 2. Search UI
* **Route**: `GET /search`
* **Features**:
  - Clean, intuitive interface matching the app's design
  - Text area for search queries
  - Optional ticker filter
  - Configurable result count (1-20)
  - Results display with:
    - Article title and description
    - Ticker badge
    - Similarity score percentage
    - Publication date
    - Link to original article

### 3. Updated Dependencies

Added to `requirements.txt`:
```
sentence-transformers>=2.2.2
numpy>=1.24.0
```

## How It Works

### Vector Embeddings
1. News articles are stored in `ticker_news_documents` table
2. The [ingest_ticker_news_embeddings notebook](notebooks/ingest_ticker_news_embeddings.py) processes these articles:
   - Combines title and description into embedding text
   - Uses `sentence-transformers/all-MiniLM-L6-v2` model (384 dimensions)
   - Stores embeddings in `ticker_news_embeddings` table with pgvector

### Search Process
1. User enters a natural language query (e.g., "What's the latest on Tesla earnings?")
2. Query is encoded using the same sentence transformer model
3. pgvector performs cosine similarity search against stored embeddings
4. Most similar articles are returned with similarity scores

### Database Schema

The `ticker_news_embeddings` table includes:
```sql
CREATE TABLE ticker_news_embeddings (
    id TEXT PRIMARY KEY,
    ticker TEXT NOT NULL,
    title TEXT NOT NULL,
    published_utc TIMESTAMPTZ,
    embedding VECTOR(384) NOT NULL,
    model_name TEXT NOT NULL,
    embedded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- HNSW index for fast similarity search
CREATE INDEX idx_ticker_news_embeddings_embedding
ON ticker_news_embeddings
USING hnsw (embedding vector_cosine_ops);
```

## Usage

### From the UI

1. Navigate to `/search` or click the "Search news articles" link on the home page
2. Enter your query in natural language:
   - "What's the latest on Apple's new products?"
   - "Tell me about Microsoft's AI initiatives"
   - "What happened with Tesla stock recently?"
3. Optionally filter by ticker (e.g., "AAPL")
4. Set the number of results you want (default: 5)
5. Click "Search" to see results

### From the API

```bash
curl -X POST http://localhost:8000/api/search \
  -H "Content-Type: application/json" \
  -d '{
    "query": "What is the latest news about Tesla?",
    "ticker": "TSLA",
    "top_k": 5
  }'
```

**Response:**
```json
{
  "query": "What is the latest news about Tesla?",
  "ticker": "TSLA",
  "results": [
    {
      "id": "abc123...",
      "ticker": "TSLA",
      "title": "Tesla Reports Q4 Earnings Beat",
      "description": "Tesla announced...",
      "article_url": "https://...",
      "published_utc": "2026-08-10T14:30:00Z",
      "similarity": 0.87
    }
  ]
}
```

## Configuration

Environment variables:

```bash
# Optional: Override the default embedding model
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2

# Optional: Override table names
EMBEDDINGS_TABLE_NAME=ticker_news_embeddings
NEWS_TABLE_NAME=ticker_news_documents
```

## Prerequisites

Before using the search feature:

1. **Run the database setup scripts:**
   ```bash
   # Create the news table
   psql -f sql/01_setup_news_table.sql
   
   # Create the embeddings table (384 dimensions)
   psql -f sql/02_setup_embeddings_table.sql
   ```

2. **Populate the news documents:**
   - Use the `/news/sync` endpoint to fetch articles
   - Or run the sync from the watchlist page

3. **Generate embeddings:**
   - Run the [ingest_ticker_news_embeddings notebook](notebooks/ingest_ticker_news_embeddings.py)
   - This will process all news documents and create embeddings

## Architecture

```
User Query
    ↓
Flask Endpoint (/api/search)
    ↓
Sentence Transformer (encode query)
    ↓
Lakebase/Postgres + pgvector (cosine similarity)
    ↓
Top-K Similar Documents
    ↓
JSON Response with Results
```

## Performance

* **Search latency**: ~100-300ms for typical queries
* **Index**: HNSW (Hierarchical Navigable Small World) for fast approximate nearest neighbor search
* **Embedding model**: Lightweight (384 dimensions), optimized for semantic similarity

## Future Enhancements

* Add chunk-based search for longer articles (using `ticker_news_chunk_embeddings`)
* Implement hybrid search (combining keyword and semantic search)
* Add more filtering options (date range, sentiment, etc.)
* Cache frequently searched queries
* Support for multi-lingual queries

## Troubleshooting

### No results returned
* Ensure the embeddings table has data (run the ingestion notebook)
* Check that pgvector extension is enabled
* Verify the news documents table is populated

### Slow search performance
* Ensure the HNSW index is created on the embeddings column
* Consider increasing the index parameters for better performance

### Model loading errors
* Ensure `sentence-transformers` is installed
* Check that the model cache directory is writable
* Verify internet connectivity (first run downloads the model)

## References

* [pgvector documentation](https://github.com/pgvector/pgvector)
* [sentence-transformers models](https://www.sbert.net/docs/pretrained_models.html)
* [HNSW algorithm](https://arxiv.org/abs/1603.09320)