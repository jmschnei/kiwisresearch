# 💾 Memory API Reference

Package `kiwis.memory`: the literature memory (a vector store of the papers retrieved by the librarian, recalled in
later runs) and a small SQLite experiment database.

---

## `MemoryRecord` (dataclass) — `memory/vector_store.py`

| Field | Description |
|-------|-------------|
| `id` | Document ID (the paper ID) |
| `text` | Title and abstract |
| `metadata` | `title`, `authors`, `year`, `source`, `venue`, `url`, `doi` |
| `embedding` | Optional precomputed vector |

## `VectorStore` (ABC)

```python
class VectorStore(ABC):
    async def initialize(self) -> None
    async def add_documents(self, records: list[MemoryRecord], embeddings=None) -> list[str]   # upsert
    async def search(self, query: str, top_k: int = 10, filters=None) -> list[tuple[str, float]]  # (id, similarity)
    async def get_document(self, doc_id: str) -> MemoryRecord | None
    async def delete_documents(self, doc_ids: list[str]) -> int
    async def close(self) -> None
```

`EmbedFn` is an async `list[str] -> list[list[float]]` (e.g. `provider.embed`).

---

## Backends

| Backend | Class | Install | Location | Embeddings without `embed_fn` |
|---------|-------|---------|----------|-------------------------------|
| `chroma` (default) | `ChromaStore(persist_dir, collection_name, embed_fn=None)` | included | `memory.persist_dir` | Chroma's built-in model |
| `qdrant` | `QdrantStore(url=None, path=None, collection_name, embed_fn=None, api_key=None)` | included | server (`url`) or embedded (`<persist_dir>/qdrant`, single process) | hashed bag of words |
| `pgvector` | `PgVectorStore(dsn, table, embed_fn=None)` | `pip install -e ".[pgvector]"` | PostgreSQL with the `vector` extension | hashed bag of words |

- **Chroma** runs its synchronous client in a worker thread; similarity = 1 − cosine distance.
- **Qdrant** derives stable UUID point IDs from the document IDs; `QDRANT_API_KEY` is used for Qdrant Cloud.
- **pgvector** stores one table per collection with a `vector` column (cosine distance), created on first write with
  the dimension of the first embeddings.
- `memory/embeddings.py` — the dependency-free fallback embedder (`hash_embed`, 384 dimensions): deterministic,
  offline, lexical only (no semantic similarity).

## `create_vector_store(memory, embed_fn=None, embed_tag=None)` — `memory/factory.py`

Builds the store selected by `memory.vector_store` (a `MemoryConfig`) and caches it per (backend, location, name).
Vectors from different embedders are not comparable, so the collection/table name carries an **embedder tag**:
`<collection>_<tag>` — e.g. `kiwis_papers_openai`, `kiwis_papers_ollama_nomic-embed-text` (sanitized),
`kiwis_papers_default` (Chroma's model) or `kiwis_papers_hash`. The server URL / DSN comes from `memory.url` or
`KIWIS_VECTOR_URL`; pgvector requires one. `reset_store_cache()` is for tests.

The `AgentFactory` chooses the embedder: OpenAI when `OPENAI_API_KEY` is set, else
`providers.ollama.embedding_model` if configured, else the store's default. If the backend library is missing or the
store fails, the librarian simply works without memory.

### How the librarian uses it

After each search it upserts the new papers and asks the store for the `top_k_related` (10) papers most similar to
the topic that were saved by **earlier** runs; those are added to the literature and the reference list with
`source: "vector_store"`.

---

## `ExperimentalDatabase` — `memory/experimental_db.py`

A lightweight SQLite store (aiosqlite) for experiment metadata. **The pipeline does not use it**: runs are kept as
`state.json` files and dashboard jobs as `job.json`. It is kept for custom tooling.

```python
db = ExperimentalDatabase(db_path="./data/experiments.db")
await db.initialize()
run_id = await db.insert_experiment(ExperimentRun(hypothesis="...", results={"test_mae_proposed": 0.41}))
run = await db.get_experiment(run_id)
runs = await db.list_experiments(status="completed")
await db.close()
```

`ExperimentRun`: `run_id`, `hypothesis`, `methodology`, `dataset`, `hyperparameters`, `results`, `artifacts_path`,
`status` (`pending` / `running` / `completed` / `failed`), `error_message`, `logs`.
`MetricComparison`: two runs compared on one metric (`better_run`).
