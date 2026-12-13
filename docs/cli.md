# 🖥️ CLI Reference

**Entry point**: `src/kiwis/cli.py` (argparse)
**Command**: `kiwis` (from `pyproject.toml` → `[project.scripts]`)

```
kiwis <COMMAND> [ARGS...]

Commands:
  init        Initialize a new Kiwis project
  research    Run the research pipeline
  check       Check that the configured models, sandbox and tools are ready
  reproduce   Re-run the experiment of a finished run and compare the results
  serve       Run the dashboard API (FastAPI)
  generate    Scaffold a new custom agent module
```

Without a command, `kiwis` prints the help.

---

## `kiwis init` — create a project

```bash
kiwis init [PROJECT_NAME]
```

| Argument | Default | Description |
|----------|---------|-------------|
| `project_name` | `kiwis-project` | Project name; a folder with this name is created |

It writes `<project_name>/kiwis_config.yaml` with the basic settings:

```yaml
project_name: "<project_name>"

pipeline:
  max_iterations: 3
  hypothesis_generation_rounds: 3
  literature_review_papers_max: 20
  peer_review_critique_rounds: 2
  auto_submit_threshold: null

sandbox:
  mode: docker  # docker | isolated
  timeout_seconds: 600
  memory_mb: 4096
  network_isolated: true

logging:
  level: INFO
  format: "default"
```

Agents, providers, memory and retention use their defaults; see the full `kiwis_config.yaml` in the repository root
for every option.

---

## `kiwis research` — run the full pipeline

```bash
kiwis research <TOPIC> [-c CONFIG] [-n ITERATIONS] [--hypothesis TEXT]
```

| Argument | Default | Description |
|----------|---------|-------------|
| `topic` | — (required) | Research topic in natural language |
| `-c, --config` | none (built-in defaults) | Path to a YAML config file |
| `-n, --iterations` | `1` | Number of independent runs of the pipeline |
| `--hypothesis` | `""` | Optional hypothesis to test; when given, the hypothesis-generation phase is skipped |

```bash
kiwis research "Improving graph neural networks for molecular property prediction"
kiwis research -c kiwis_config.ollama.yaml "sentiment classification of short product reviews"
kiwis research -c kiwis_config.yaml -n 3 --hypothesis "A GAT beats a random forest on ESOL" "molecular property prediction"
```

**What a run does** (`run_research`):

1. Loads the settings (`load_settings(config)`: the YAML file, or the defaults) and sets up logging.
2. For each iteration creates `<paths.output>/runs/<YYYYmmdd-HHMMSS>-<n>/`.
3. Builds the sandbox with `make_sandbox` (Docker, falling back to the isolated subprocess sandbox when no Docker
   daemon answers), the `AgentFactory` (one LLM provider per agent, a shared `UsageTracker`) and the
   `ResearchPipeline` with its default phases.
4. Runs `pipeline.run(topic, hypothesis)`.
5. Always writes `state.json` (also when a phase fails), and logs the duration, the estimated tokens and cost, the
   paper paths and the errors.

A run folder contains the paper (`paper.tex`, `paper.pdf` when `pdflatex` is installed, earlier drafts
`paper_v<n>.tex`), `references.bib`, the experiment script (`experiment.py`) and its `sandbox/` files, the
reproducibility `manifest.json`, the LLM transcripts in `llm/`, and `state.json`.

---

## `kiwis check` — pre-flight checks

```bash
kiwis check [-c CONFIG] [--ping]
```

Checks without calling any model (unless `--ping` is given):

| Check | Required | What is verified |
|-------|----------|------------------|
| `<provider>:<model> (<agents>)` | yes | Ollama: the server answers and the model is pulled. Cloud providers: the API key environment variable is set |
| `embeddings ollama:<model>` | no | The embedding model is pulled (when memory is enabled and `providers.ollama.embedding_model` is set) |
| `sandbox network` | no | Warns when `sandbox.network_isolated: false` (experiment code can reach the internet) |
| `sandbox docker` / `sandbox isolated` | no | Docker answers / the experiment libraries (numpy, pandas, scikit-learn, matplotlib) are installed |
| `pdflatex` | no | Found; otherwise the paper is delivered as `.tex` only |

`--ping` also sends a one-line prompt to every model in use (for local models this loads them once) and reports the
latency. The exit code is `0` when every required check passes, `1` otherwise.

```
[OK  ] ollama:llama3.2:3b (ideation, librarian, ...): pulled; context window 16384, timeout 600s
[WARN] pdflatex: not found: the paper is delivered as .tex only
Ready to run.
```

---

## `kiwis reproduce` — re-run an experiment

```bash
kiwis reproduce <RUN_DIR> [-c CONFIG]
```

| Argument | Default | Description |
|----------|---------|-------------|
| `run_dir` | — (required) | A finished run: `output/runs/<stamp>` or a dashboard job `output/jobs/<id>` (needs `state.json`) |
| `-c, --config` | none | Config for the sandbox; without it, the built-in defaults with the same kind of sandbox (Docker / isolated) as the original run |

Runs the script whose results were reported again, in a fresh sandbox with the network access the original had, and
compares every metric (identical / within the original seed-to-seed noise / different / missing), the hypothesis
verdict, the downloaded data files and the library versions. The report is printed and saved to
`<RUN_DIR>/reproductions/<stamp>/reproduction.json`. Exit code `0` when the results were reproduced (identical or
within noise), `1` otherwise.

```
REPRODUCED (within seed noise)  [4.9s, docker, network]
  within_noise  test_f1_baseline_tfidf: 0.75597 -> 0.751486
  within_noise  test_f1_proposed: 0.702622 -> 0.701766
  hypothesis verdict: not_supported -> not_supported (same)
```

---

## `kiwis serve` — dashboard API

```bash
kiwis serve [-c CONFIG] [--host 127.0.0.1] [--port 8000] [--cors-origin ORIGIN ...]
```

`--cors-origin` (repeatable) sets the origins the dashboard may call the API from, e.g.
`--cors-origin http://localhost:3010` when port 3000 is taken. It replaces the default list (`localhost`/`127.0.0.1` on
ports 3000 and 5173).

Starts the FastAPI backend with uvicorn (needs `pip install -e ".[api]"`). Research jobs are stored in
`<paths.output>/jobs/p-<id>/` and restored when the server restarts; the runs of `kiwis run` in
`<paths.output>/runs/` are listed read-only. See the [REST API reference](api-reference/rest-api.md)
and the `ui/` folder for the React dashboard.

---

## `kiwis generate` — scaffold a custom agent

```bash
kiwis generate <NAME> [-o OUTPUT_DIR] [--force]
```

| Argument | Default | Description |
|----------|---------|-------------|
| `name` | — (required) | Agent name, e.g. `statistician` (letters, digits, underscores; starts with a letter) |
| `-o, --output` | `.` | Output directory (created if needed) |
| `--force` | off | Overwrite an existing file |

Writes `<OUTPUT_DIR>/<name>_agent.py` with a `BaseAgent` subclass (`StatisticianAgent`) whose `execute()` returns an
empty `AgentOutput`, ready to be filled in. To use it in the pipeline, register it in the agent configuration and add a
pipeline node (see [Contributing](contributing.md)).

---

## Other entry points

```toml
[project.scripts]
kiwis = "kiwis.cli:main"
kiwis-init = "kiwis.cli:init_command"          # same as `kiwis init`
kiwis-research = "kiwis.cli:research_command"  # same as `kiwis research`
```

## Programmatic use

```python
import asyncio
from kiwis.cli import run_research

state = asyncio.run(run_research(
    topic="Transformer architectures for time series forecasting",
    config_path="kiwis_config.ollama.yaml",   # or None for the defaults
    iterations=1,
    hypothesis="",                            # optional starting hypothesis
))
print(state.hypothesis)
print(state.execution_results.get("metrics"))
print(state.errors)
```

## Logging

Format `%(asctime)s | %(name)-20s | %(levelname)-8s | %(message)s` on stdout, level from `logging.level`.

```
2026-11-29 20:08:18,101 | kiwis.cli            | INFO     | Starting research for: handwritten digit classification ...
2026-11-29 20:08:18,102 | kiwis.cli            | INFO     | Iteration 1/1 -> output/runs/20261129-200818-1
2026-11-29 20:21:40,733 | kiwis.cli            | INFO     | Iteration 1 finished in 802s, 87120 tokens (estimated), $0.0000
```

## Errors

| Situation | Behaviour |
|-----------|-----------|
| No topic | argparse error (required positional argument) |
| Config file missing or invalid | Exception while loading the YAML |
| A model is not available (no API key, Ollama down) | Run `kiwis check` first; during a run the failing phase is recorded in `state.errors` |
| No Docker daemon with `sandbox.mode: docker` | Falls back to the isolated subprocess sandbox (warning logged) |
| A phase fails | Retried with backoff; the error is recorded in `state.errors` and `state.json` is still written |
| Experiment timeout | `ExecutionResult.status = TIMEOUT`; the engineer tries to fix the script, otherwise the run is marked failed |
