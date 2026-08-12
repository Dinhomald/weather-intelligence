# Weather Intelligence — README_WEATHER.md

## Data source

**National Weather Service API (api.weather.gov).** No API key, generous rate
limits, and the free-text fields (`description`/`instruction` on alerts,
`detailedForecast` on forecast periods) are exactly the kind of narrative
text this pipeline is built to embed. US-only coverage, which is fine for
this exercise — `weather_client.py` ships a small table of US city
centroids (`_KNOWN_LOCATIONS`) so `/weather/sync` can accept `"Chicago, IL"`
style strings instead of requiring callers to already know lat/lon.

## Schema decisions

**`weather_documents`** (`sql/05_setup_weather_documents_table.sql`) — one
row per alert or forecast period. `source_type` is a `CHECK` constrained to
`'alert' | 'forecast'` rather than free text, since the retrieval layer
never needs anything else. `id` is the NWS alert id for alerts; for forecast
periods (which have no stable id from NWS) it's built as
`forecast-{gridId}-{gridX}-{gridY}-{periodNumber}-{startTime}`, so re-running
`/weather/sync` upserts instead of duplicating.

**`weather_embeddings`** (`sql/06_setup_weather_embeddings_table.sql`) — one
row per chunk, `VECTOR(384)` to match `sentence-transformers/all-MiniLM-L6-v2`
(the same model the existing `ticker_news_chunk_embeddings` pipeline uses,
so both stay queryable with the same `<=>` cosine-distance convention). FK
to `weather_documents.id` with `ON DELETE CASCADE`. HNSW index on
`embedding` for retrieval performance, same as the news pipeline.

**Chunking**: `CHUNK_SIZE=800`, `CHUNK_OVERLAP=100` (character sliding
window), matching the existing news pipeline's parameters for consistency.
In practice most NWS forecast periods are well under 800 characters and end
up as a single chunk — chunking mainly kicks in for alerts where
`description` + `instruction` are concatenated into one longer
`narrative_text`.

## Pipeline: sync → embed → search

**1. Sync (harvest)** — `POST /weather/sync`
```bash
curl -X POST http://localhost:8000/weather/sync \
  -H "Content-Type: application/json" \
  -d '{"locations": ["Chicago, IL", "Austin, TX"], "limit": 20}'
```
Resolves each location to an NWS grid point, fetches active alerts once per
state (not per city — alerts are state-scoped) and forecast periods per
location, normalizes both into `weather_documents` rows, and upserts.

**2. Embed** — `notebooks/ingest_weather_embeddings.py`
```bash
python notebooks/ingest_weather_embeddings.py
```
Plain psycopg2 script (no Spark / `spark.write.jdbc` anywhere — reads via
`lakebase.get_connection()`, writes via `psycopg2.extras.execute_values`
with `%s::vector` casts). Only processes documents with no existing row in
`weather_embeddings` (`LEFT JOIN ... WHERE document_id IS NULL`), so
re-running it after another `/weather/sync` only embeds what's new.

**3. Search (retrieve)** — `POST /weather/search`
```bash
curl -X POST http://localhost:8000/weather/search \
  -H "Content-Type: application/json" \
  -d '{"query": "flash flood risk this weekend", "top_k": 5}'
```
Embeds the query with the same model instance loaded once at app startup
(`get_embedding_model()`, reused from the news pipeline), runs cosine
similarity via pgvector's `<=>` operator, returns the top `top_k` matches
(clamped 1–20) with `location`, `headline`, `chunk_text`, `similarity`.
Empty `weather_embeddings` table returns `{"results": []}` instead of
erroring.

## Setup order

1. Run `sql/05_setup_weather_documents_table.sql` in the Lakebase SQL editor
2. Run `sql/06_setup_weather_embeddings_table.sql`
3. `POST /weather/sync`
4. `python notebooks/ingest_weather_embeddings.py`
5. `POST /weather/search`

## Known limitations / what I'd improve with more time

- US-only, and the city-to-lat/lon table is hardcoded to 8 cities — a real
  version would use a geocoding API instead of a static dict.
- No scheduled re-sync (stretch goal not implemented) — alerts go stale
  between manual `/weather/sync` calls.
- `/weather/sync` fetches alerts/forecasts sequentially per location; for
  many locations this would benefit from the same kind of batching/
  concurrency the news pipeline's Spark UDF gets, just via
  `concurrent.futures.ThreadPoolExecutor` instead (per the assignment's
  guidance not to reach for Spark on the write path).
- No `source_type` filter on `/weather/search` yet (the news `/api/search`
  has an equivalent `ticker` filter) — straightforward to add as an optional
  `WHERE d.source_type = %s`.
