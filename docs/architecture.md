# 🏗️ Architecture

## 1. Design overview

Kiwis runs the research cycle as a **pipeline of specialized agents** over one shared state. The orchestrator orders
the phases as a directed acyclic graph; each phase is one agent (the peer-review phase loops between the reviewer and
the writer). Agents communicate only through the `PipelineState`: each reads what earlier phases wrote and adds its
own results.

The central design decision is **who is trusted with what**. Language models write hypotheses, plans, code, prose and
reviews. Everything that must be correct is produced or checked by code:

| Produced by code | Where |
|------------------|-------|
| Metrics (parsed from the experiment's output) | `agents/engineer_agent.py` |
| Statistics over seeds, paired t-test | `agents/statistics.py` |
| Hypothesis verdict, metric ranking | `agents/data_analyst_agent.py` |
| Results table in the paper | `agents/writer_agent.py` |
| Reference list and bibliography; removal of invented citations | `papers/references.py` |
| Datasets offered to the experiment (verified to load) | `execution/dataset_discovery.py` |
| Corrections of contradicted conclusions, hypothesis claims, dataset names | `agents/comparison_check.py`, `papers/hypothesis_check.py`, `papers/dataset_check.py` |
| Review scores and the accept / revise decision | `orchestrator/review_loop.py` |

## 2. Data flow

```
topic (+ optional hypothesis)
  │
  ▼
[Ideation]      hypothesis: "<proposed> achieves better <metric> than <baseline> on <dataset>"
  │
  ▼
[Librarian]     arXiv + Semantic Scholar (+ papers recalled from the vector store)
  │             → literature review, references (the only citable keys)
  ▼
[Architect]     methodology, datasets, baselines, metrics
  │
  ▼
[Engineer]      dataset discovery (online) → script → sandbox → check → fix (≤ 3)
  │             → metrics, per-seed results, data source, every attempt
  ▼
[Analyst]       computed ranking, statistics, verdict → conclusions, limitations
  │
  ▼
[Writer]        paper JSON → computed table, fixes, citation check → LaTeX → PDF
  │
  ▼
[Reviewer] ⇄ [Writer]   review → revise → review … (≤ peer_review_critique_rounds)
  │
  ▼
state.json, paper.tex/.pdf, references.bib, sandbox/, llm/ transcripts
```

A failed experiment does not stop the run: the analyst reports that there are no results, the writer says the
hypothesis was not tested, and the reviewer judges the paper with that fact.

## 3. Layers

| Layer | Package | Main pieces |
|-------|---------|-------------|
| Entry points | `cli.py`, `api/` | `kiwis research / check / serve / init / generate`; FastAPI + WebSocket for the dashboard (`ui/`) |
| Orchestration | `orchestrator/` | `ResearchPipeline`, `PipelineState`, `AgentFactory`, `review_loop` |
| Agents | `agents/` | Seven agents, statistics, parsing, comparison checks |
| Papers | `papers/` | References, citation verification, hypothesis and dataset checks, LaTeX escaping |
| Execution | `execution/` | `DockerSandbox`, `IsolatedSandbox`, `make_sandbox`, dataset discovery |
| Memory | `memory/` | Chroma / Qdrant / pgvector literature store |
| Models | `models/` | OpenAI, Anthropic, DeepSeek, Ollama providers; usage and cost tracking; transcripts |
| Configuration | `config/` | Pydantic settings loaded from YAML |

## 4. Main components

### ResearchPipeline (`orchestrator/pipeline.py`)
Seven nodes sorted topologically; each node retries with exponential backoff and records its attempts in the
timeline. The pipeline emits events (step started / finished / failed / skipped, progress inside a step, review rounds) to listeners — the
API turns them into WebSocket messages — and can pause before the next step and re-run a single phase.

### AgentFactory (`orchestrator/agent_factory.py`)
Builds each agent with its configured model: one cached provider per name (`ProviderPool`), wrapped in a
`MeteredProvider` that estimates tokens and cost and writes the transcript of every LLM call. It also hands the
librarian the vector store, the writer the output folder and the engineer the sandbox and the dataset finder.

### Sandboxes (`execution/`)
`DockerSandbox` runs each script in a throw-away container (no network unless enabled, memory limit, 1 CPU, no
capabilities) and copies files in and out instead of mounting host paths. `IsolatedSandbox` is a plain subprocess for
trusted local use. Without Docker, `make_sandbox` falls back to the isolated sandbox.

### Dashboard backend (`api/`)
`JobManager` runs each research job as an asyncio task with its own settings copy (model override, depth, token cap,
budget), persists it to `<output>/jobs/<id>/` and restores it on restart. `views.py` turns the state into the JSON the
dashboard shows — including the experiment report, computed with the same functions the pipeline uses.

## 5. Design patterns

| Pattern | Where | Purpose |
|---------|-------|---------|
| Abstract base classes | `LLMProvider`, `CodeSandbox`, `VectorStore`, `BaseAgent` | Interchangeable implementations |
| Factory | `AgentFactory`, `create_provider`, `make_sandbox`, `create_vector_store` | Build from configuration |
| Decorator | `MeteredProvider` | Usage tracking and transcripts without touching the providers |
| DAG + topological sort | `ResearchPipeline` | Phase order from dependencies |
| Shared state | `PipelineState` | The agents' only communication channel |
| Retry with exponential backoff | `PipelineNode.execute()` | Tolerate transient LLM / network failures |
| Observer | pipeline listeners, `EventBus` | Live dashboard updates |
| Deterministic guards | `*_check.py`, `references.py`, `statistics.py` | Correct what models get wrong |

## 6. Security and isolation

- Experiment code is generated by a model: run it in **Docker** (`sandbox.mode: docker`) unless you trust it.
- Docker: network `none` by default, memory limit, 1 CPU, PID limit, `--cap-drop ALL`, `no-new-privileges`, no host
  mounts; containers are removed also on timeout or error.
- `sandbox.network_isolated: false` gives experiment code internet access to download data; in Docker's bridge
  network the local network is reachable too.
- The isolated sandbox does **not** isolate network or filesystem.
- API keys are read from environment variables; vector store credentials preferably from `KIWIS_VECTOR_URL`.
- The API has no authentication: bind it to localhost (the default) or put it behind a reverse proxy.
