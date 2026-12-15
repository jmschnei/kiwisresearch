# 🌐 REST API Reference

Package `kiwis.api`: the FastAPI backend of the dashboard (`ui/`). Start it with `kiwis serve` (needs
`pip install -e ".[api]"`); interactive documentation is served at `/docs`.

```python
from kiwis.api import create_app
app = create_app(settings)   # also accepts a custom pipeline builder and jobs directory (tests)
```

## Conventions

- Base path `/api/v1` (plus `GET /health` and the WebSocket `/ws/events`).
- Every response is an envelope:

  ```json
  {"success": true, "data": {...}, "meta": {"requestId": "5a8088d81ee9", "timestamp": "...", "version": "0.1.0"}}
  {"success": false, "code": "VALIDATION_ERROR", "message": "days: Input should be greater than or equal to 1", "error": {...}}
  ```

  Error codes: `HTTP_404`, `HTTP_409` (e.g. re-running a step of a running job), `VALIDATION_ERROR` (422),
  `UPSTREAM_ERROR` (502, arXiv unreachable).
- CORS allows the Vite dev servers (`localhost:3000`, `localhost:5173`); `kiwis serve --cors-origin` replaces that list.

## Jobs

A dashboard research run is a **job** (`p-<8 hex>`), stored in `<paths.output>/jobs/<id>/` (`job.json` with metadata,
steps, logs and usage; `state.json`; the run's files). Jobs are restored when the server starts; a job that was
running is marked failed and its steps can be re-run. Finished jobs can be cleaned up automatically
(`retention.*`) or on demand.

Runs started with `kiwis run` (`<paths.output>/runs/<name>/` with a `state.json`) are listed too, as read-only jobs
`cli-<name>` with `"source": "cli"`: their steps come from the state's timeline, and the dashboard never writes into
their folder. Deleting one or re-running its steps answers 409, and retention and cleanup skip them. Their token
counts are 0, because `kiwis run` does not save its usage.

While a step runs, agents report progress (`step_progress` pipeline events). The engineer reports the dataset search,
each script run and its outcome, and why it asks for a fix. `JobManager` turns these into `log_entry` lines.

`JobManager` (`api/jobs.py`) builds a per-job copy of the settings from the request:

| Request field | Effect |
|---------------|--------|
| `title` | The research topic |
| `hypothesis` | Optional; skips hypothesis generation |
| `model` | Use this model for every agent (`auto` / `default` keep the configured models) |
| `maxTokensPerIteration` | Caps each agent's `max_tokens` |
| `depthLevel` | Review rounds: `fast` = 1, `standard` = configured, `deep` = +1, `max` = +2 |
| `budgetUsd` | Cancel the job when the estimated cost exceeds it (0 = no limit) |
| `type`, `domain`, `agentIds` | Stored and shown; they do not change the run |

## Endpoints

### Pipelines

| Method & path | Description |
|---------------|-------------|
| `GET /health` | Liveness |
| `GET /config` | Providers (availability, models, key variable), agents, sandbox, memory, pipeline settings, external services |
| `GET /pipelines` | All jobs |
| `POST /pipelines` | Start a job (`CreateResearchRequest`) → `{pipelineId, status}` (201) |
| `GET /pipelines/{id}` | One job: status, progress, steps, tokens, cost, elapsed time, error |
| `PATCH /pipelines/{id}/status` | `{"status": "paused" \| "active" \| "failed", "reason"}` — pause before the next step, resume, or stop (409 if already finished) |
| `DELETE /pipelines/{id}` | Cancel if running and delete its files |
| `GET /pipelines/{id}/steps` | The seven steps with status, justification and artifacts |
| `GET /pipelines/{id}/logs?limit=200` | Log entries |
| `POST /pipelines/reexecute` | `{"pipelineId", "stepNum", "cascade": false}` — re-run one step (or that step and every later one); 409 while running |

### Storage

| Method & path | Description |
|---------------|-------------|
| `GET /storage` | Jobs on disk, bytes, retention settings |
| `POST /storage/cleanup` | `{"olderThanDays", "keepLast", "dryRun"}` — delete finished jobs |

### Agents

| Method & path | Description |
|---------------|-------------|
| `GET /swarm/health` | `totalAgents`, `activeAgents`, `healthyAgents`, `unhealthyAgents`, `lastHeartbeat` |
| `GET /swarm/agents` | The seven agents with their current status across all jobs (idle, waiting, running), errors, tokens and cost |
| `POST /swarm/{agentId}/restart` | Re-run this agent's step in the most recent finished job where it failed |

### Costs (estimated tokens and USD)

| Method & path | Description |
|---------------|-------------|
| `GET /costs?pipeline_id=` | Totals for one job or all jobs |
| `GET /costs/history?pipeline_id=&days=30` | Per UTC day: `{date, tokens, costUsd, pipelines}` (`pipelines` = jobs that spent something that day); all jobs without `pipeline_id`; `days` 1–3650 |
| `GET /costs/breakdown/{id}` | Per agent |

### Results

| Method & path | Description |
|---------------|-------------|
| `GET /results/{id}/paper` | Title, abstract, sections, references (cited / not cited), citation report, hypothesis verdict, paper versions, PDF availability |
| `GET /results/{id}/experiment` | The experiment report (below) |
| `GET /results/{id}/reproducibility` | `{manifest, canReproduce, running, reproductions}` — the run's `manifest.json` and its re-runs, newest first (see [Execution](execution.md)) |
| `POST /results/{id}/reproduce` | Re-run the experiment in a fresh sandbox in the background (202); 409 while the job or another re-run is running, or without a script |
| `GET /results/{id}/review` | Review rounds with scores per criterion, weaknesses, required changes and the decision |
| `GET /results/{id}/artifacts` | Files of the job (`.pdf`, `.tex`, `.bib`, `.py`, `.csv`, `.json`, `.md`, images) |
| `GET /results/{id}/artifacts/{artifactId}/download` | Download one file; `?inline=true` lets the browser show it (the paper's `pdfUrl` uses it) |

`GET /results/{id}/experiment` is computed from the saved state with the pipeline's own functions:

| Key | Content |
|-----|---------|
| `hypothesis`, `status`, `debugIterations` | |
| `verdict` | `{verdict, detail, significanceTested, comparisons}`; `verdict` is one of the analyst's verdicts, `untested` (no results) or `undetermined` (proposed method not identifiable); each comparison: `kind`, `lowerIsBetter`, `proposed`, `proposedValue`, `baseline`, `baselineValue`, `outcome`, `p`, `n`, `wins` |
| `metrics` | Rows `{name, mean, std, n, kind, lowerIsBetter, role, best}`; printed run settings such as `seed` are left out |
| `perSeed` | The per-seed values |
| `data` | `sources`, `used`, `chosen` (the verified candidate loaded), `inferred`, `synthetic`, `candidates`, `searchNames`, `network`, `mismatch` |
| `warnings` | Codes: `failed`, `synthetic`, `no_source`, `single_run`, `identical_seeds`, `identical_methods`, `proposed_copies`, `implausible`, `kept_earlier_run`, `constant_method`, `majority_average`, `method_mismatch` (with `detail`) |
| `analysis` | `conclusions`, `limitations`, `recommendations` |
| `attempts` | Every script run (code, status, output, problem sent to the fix, which run was used) |
| `corrections` | Automatic corrections: `conclusions`, `hypothesisClaims`, `datasetNames`, `citations` (`before` / `after`) |

Non-finite numbers are returned as `null`.

### Search

| Method & path | Description |
|---------------|-------------|
| `GET /search/papers?q=&n=20` | arXiv search (the Library page) |
| `GET /search/suggest?topic=&domain=` | Five recent arXiv titles for the topic (autocomplete) |

## WebSocket `/ws/events`

Every message is `{"type", "payload", "timestamp"}`; the dashboard uses them to refresh its queries.

| Type | Payload |
|------|---------|
| `pipeline_update` | `pipelineId`, `status`, `progress`, `activeAgents` |
| `step_update` | `pipelineId`, `stepNum`, `agent`, `status`, `output` |
| `agent_status_change` | `agentId`, `previousStatus`, `newStatus`, `reason` |
| `cost_update` | `pipelineId`, `tokensSinceLastUpdate`, `totalTokens`, `costUsd` (after each LLM call) |
| `log_entry` | One log line (`pipelineId`, `agent`, `text`, `type`, …) |
| `reproduction_update` | `pipelineId`, `status` (`running`, `done`) |

Slow clients drop events rather than block the pipeline.
