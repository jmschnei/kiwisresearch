# ⚙️ Configuration API Reference

Package `kiwis.config`: Pydantic models for the whole configuration, loaded from one YAML file.

```python
from kiwis.config.settings import load_settings, Settings

settings = load_settings("kiwis_config.yaml")   # or load_settings(None) -> Settings.default()
```

The repository ships three ready-made files: `kiwis_config.yaml` (cloud models), `kiwis_config.ollama.yaml` (every
agent on a small local model, for a quick free end-to-end test) and `kiwis_config.ollama-mixed.yaml`.

> **Not every setting has an effect yet.** The fields marked *(not used)* below are validated and shown in the
> dashboard's Settings page, but no code reads them.

---

## `Settings` — `config/settings.py`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `project_name` | `str` | `"kiwis-research"` | Project name |
| `paths` | `PathsConfig` | | Directories |
| `pipeline` | `ResearchPipelineConfig` | | Pipeline flow |
| `sandbox` | `SandboxConfig` | | Experiment sandbox |
| `logging` | `LoggingConfig` | | Logging |
| `memory` | `MemoryConfig` | | Literature vector store |
| `retention` | `RetentionConfig` | | Automatic cleanup of finished dashboard jobs |
| `agents` | `AgentRegistry` | | Per-agent model settings |
| `providers` | `ProviderRegistry` | `ProviderRegistry.with_defaults()` | LLM providers |
| `default_provider`, `default_model` | `str` | `"openai"`, `DEFAULT_MODEL` | *(not used)* |

`Settings.from_file(path)`, `Settings.default()`, `load_settings(path | None)`.

The YAML may use a simpler layout than the models; a validator normalizes it:

- agents are written without `role` (the key is the role);
- `providers:` entries are **merged** into the built-in providers, so a file only lists what it changes;
- an `ollama:` block with `enabled: true` overrides the Ollama provider's `base_url`, `default_model`,
  `timeout_seconds`, `context_window` and `embedding_model`.

### `PathsConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `output` | `output` | Root of everything produced: CLI runs in `runs/`, dashboard jobs in `jobs/` |
| `data`, `experiments`, `artifacts`, `papers_dir`, `sandbox_workspace` | `data`, `data/experiments`, `output/artifacts`, `output/papers`, `/tmp/kiwis_sandbox` | *(not used)* — each run writes inside its own output folder |

### `ResearchPipelineConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `peer_review_critique_rounds` | `2` (≥ 1) | Maximum number of reviews: review → revise → review … (1 = a single review, no revision) |
| `auto_submit_threshold` | `None` (0–1) | Stop revising once the review score / 10 reaches this value |
| `max_iterations` | `10` | *(not used)* — use `kiwis research -n` for repeated runs |
| `hypothesis_generation_rounds` | `3` | *(not used)* |
| `literature_review_papers_max` | `20` | *(not used)* — each source returns 10 papers, at most 40 references are kept |
| `max_paper_length` | `8` | *(not used)* |

### `SandboxConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `mode` | `"docker"` | `docker` (one container per run, falls back to `isolated` without a Docker daemon) or `isolated` (plain subprocess: no network or filesystem isolation, trusted use only) |
| `timeout_seconds` | `600` | Time limit per script run |
| `memory_mb` | `4096` | Container memory limit (Docker only) |
| `network_isolated` | `True` | `False` lets experiment code download public data (in Docker's bridge network the local network is reachable too) |
| `dataset_discovery` | `True` | With network access: search OpenML / Hugging Face for real datasets and offer the engineer only verified ones |
| `gpu_available` | `False` | *(not used)* |

### `LoggingConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `level` | `"INFO"` | Log level of the CLI and the API server |
| `format`, `file` | | *(not used)* — the CLI logs to stdout with a fixed format |

### `MemoryConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `enabled` | `True` | Index retrieved papers and recall them in later runs |
| `vector_store` | `"chroma"` | `chroma`, `qdrant` or `pgvector` (see [Memory](memory.md)) |
| `persist_dir` | `"./chroma_kiwis"` | Chroma data; embedded Qdrant uses `<persist_dir>/qdrant` |
| `collection` | `"kiwis_papers"` | Collection name; an embedder tag is appended (`kiwis_papers_openai`) so vectors of different models never mix |
| `url` | `None` | Qdrant server URL or PostgreSQL DSN; prefer the `KIWIS_VECTOR_URL` environment variable |

### `RetentionConfig`

Automatic cleanup of finished dashboard jobs (`<output>/jobs`). Off unless a limit is set; only completed or failed
jobs are removed, oldest first.

| Field | Default | Description |
|-------|---------|-------------|
| `max_age_days` | `None` | Delete finished jobs older than this |
| `max_jobs` | `None` | Keep at most this many finished jobs |

---

## Agents

### `AgentRole(str, Enum)` — `config/agents.py`
`IDEATION`, `LIBRARIAN`, `EXPERIMENT_ARCHITECT`, `ENGINEER`, `DATA_ANALYST`, `WRITER`, `REVIEWER`.

### `AgentConfig`

| Field | Default | Description |
|-------|---------|-------------|
| `role` | — | The agent's role (filled in from the YAML key) |
| `model` | `DEFAULT_MODEL` (`gpt-6.2-sol`) | Model name; `ollama/<name>` runs on Ollama |
| `provider` | `None` | Provider name; `None` infers it from the model name (`claude-*` → anthropic, `deepseek-*` → deepseek, `gpt-*`/`o1`/`o3` → openai, `llama*`/`mistral*`/`phi*`/`gemma*`/`qwen*`/names with `:` → ollama) |
| `temperature` | per role (see below) | Sent to models that support sampling (DeepSeek, Ollama, older OpenAI models); it is not sent to current OpenAI and Claude reasoning models, which have fixed sampling |
| `max_tokens` | `32000` | Reasoning tokens count against this limit |
| `enabled` | `True` | Only `kiwis check` honours it; the pipeline always runs every agent |
| `system_prompt_path` | `None` | *(not used)* — prompts are built into the agents |

### `AgentRegistry`

One `AgentConfig` per role, with these default temperatures: ideation 0.7, librarian 0.2, experiment_architect 0.4,
engineer 0.2, data_analyst 0.3, writer 0.4, reviewer 0.1. `get_agent(role)`.

```yaml
agents:
  engineer:
    model: "qwen2.5-coder:7b"     # provider inferred: ollama
    temperature: 0.2
  reviewer:
    model: "claude-opus-5-5"
```

---

## LLM providers — `config/llm_providers.py`

### `LLMProviderType`
`OPENAI`, `ANTHROPIC`, `DEEPSEEK`, `AZURE`, `OLLAMA` (Azure has no provider implementation).

### `LLMProviderConfig`

| Field | Description |
|-------|-------------|
| `provider_type`, `name` | Type and display name |
| `api_key_env_var` | Environment variable holding the key (`None` for Ollama) |
| `base_url` | API endpoint (DeepSeek, Ollama) |
| `default_model`, `supported_models` | Shown in the dashboard |
| `rate_limit_rpm`, `rate_limit_tpd` | *(not used)* |
| `timeout_seconds` | Ollama: seconds to wait for one reply (CPU inference is slow) |
| `context_window` | Ollama: `num_ctx`; Ollama's small default would silently truncate the agents' long prompts |
| `embedding_model` | Ollama: local model for literature-memory embeddings (e.g. `nomic-embed-text`) |

### `ProviderRegistry`

`providers: dict[str, LLMProviderConfig]`, `default`; `register()`, `get_provider()`, `get_default()`,
`available_models`, `with_defaults()`, `from_yaml(path)`.

Built-in providers (`with_defaults()`):

| Name | Key variable | Default model |
|------|--------------|---------------|
| `openai` | `OPENAI_API_KEY` | `gpt-6.2-sol` |
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-opus-5-5` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-v4-pro` (`https://api.deepseek.com/v1`) |
| `ollama` | — | `llama3.2` (`http://localhost:11434`, or `OLLAMA_BASE_URL`) |

Model IDs and their retirement notes live in `models/defaults.py`.

---

## Environment variables

| Variable | Used for |
|----------|----------|
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY` | Cloud providers (OpenAI also provides literature embeddings when set) |
| `OLLAMA_BASE_URL` | Ollama endpoint (overrides the config) |
| `SEMANTIC_SCHOLAR_API_KEY` | Higher Semantic Scholar rate limit; without it searches often get HTTP 429 |
| `KIWIS_VECTOR_URL` | Qdrant URL or pgvector DSN |
| `QDRANT_API_KEY` | Qdrant Cloud |

---

## YAML files in `config/`

`src/kiwis/config/agents.yaml` and `llm_providers.yaml` are reference copies of the defaults; they are **not loaded**.
The defaults come from the Pydantic models above, and everything is overridden from the file given with `-c`.
