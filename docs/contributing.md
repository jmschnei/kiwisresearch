# 🤝 Contributing to Kiwis Research

## Project layout

```
.
├── pyproject.toml              # Package, extras, tool settings (Python 3.11+)
├── kiwis_config*.yaml          # Ready-made configurations (cloud, Ollama, mixed)
├── Dockerfile, compose.yaml    # API + dashboard deployment
├── src/kiwis/                  # Python package (see docs/index.md for the module map)
├── ui/                         # React + Vite + TypeScript dashboard
├── tests/unit/                 # Fast tests, no network or models needed
├── tests/integration/          # Pipeline wiring
├── docs/                       # This documentation
└── output/                     # Runs (runs/), dashboard jobs (jobs/) — not versioned
```

## Development setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,api,experiments]"     # add pgvector if you work on that backend

cd ui && npm install && cd ..
```

Environment variables (only the providers you use): `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`;
`SEMANTIC_SCHOLAR_API_KEY` avoids rate limits. For local models run `ollama serve` (see the README). Check the setup
with `kiwis check -c <config>`.

Run the dashboard in development:

```bash
kiwis serve -c kiwis_config.ollama.yaml        # API on :8000
cd ui && npm run dev                           # dashboard on :3000, proxies /api to :8000
```

`VITE_API_BASE_URL` and `VITE_WS_URL` point the dashboard at another backend.

## Tests and checks

```bash
pytest tests/unit -q          # ~250 tests, < 1 min; Docker sandbox tests are skipped without a daemon
pytest tests -q               # everything
cd ui && npm run typecheck    # TypeScript
```

Unit tests use fake LLM providers and fake sandboxes, so they need no keys and no network. Real runs are for
checking behaviour end to end: `kiwis research -c kiwis_config.ollama.yaml "<topic>"`, then look at
`output/runs/<run>/state.json` and the transcripts in `llm/`.

Style: `black` and `ruff` with line length 100 (`black src tests`, `ruff check src tests`); type hints on public
functions. Docstrings explain *why*, especially for the checks that guard against model mistakes — they usually cite
the real run that motivated them.

## Principles

- **Numbers, verdicts and references come from code.** Models write text and code; metrics are parsed from the
  experiment's output, statistics and verdicts are computed, tables are built from measured values, and only
  retrieved papers may be cited. When a model gets something wrong repeatedly, add a deterministic check (see
  `agents/comparison_check.py`, `papers/hypothesis_check.py`, `papers/dataset_check.py`) rather than another prompt rule.
- **Small local models must work.** Parse tolerantly (`agents/parsing.py`), keep prompts explicit, and test with
  replies as messy as real ones.
- **Never lose work.** A failed phase still leaves `state.json`; a broken revision keeps the previous paper; a fix
  that breaks a working experiment keeps the working run.

## Extending

### A new agent

`kiwis generate <name> -o src/kiwis/agents` writes a `BaseAgent` subclass. The built-in pipeline has a fixed set of
roles and phases, so wiring a new agent into it takes several steps:

1. Add the role to `AgentRole` and a default `AgentConfig` to `AgentRegistry` (`config/agents.py`).
2. Map the role to the class in `AgentFactory._agent_classes()` (`orchestrator/agent_factory.py`) and export the
   class from `agents/__init__.py`.
3. Add a `PipelinePhase` and a node in `ResearchPipeline.build_default_pipeline()` with its `depends_on`, and a
   `_run_<phase>` method that calls `self._run_agent("<role>", state)`.
4. For the dashboard: add the phase to `api/catalog.py` (`PHASE_TABLE`, `UI_AGENTS`) and the agent to the UI.

For experiments outside the built-in flow, build a pipeline yourself:

```python
pipeline = ResearchPipeline(settings=settings, agent_factory=my_factory, sandbox=sandbox)
pipeline.build_default_pipeline()
pipeline.add_node("statistics", PipelinePhase.REVISION, my_async_step, depends_on=[PipelinePhase.ANALYSIS])
```

### A new LLM provider

1. Implement `LLMProvider` (`chat`, `generate_text`, `embed`) in `models/providers/<name>_provider.py`; raise in the
   constructor when credentials are missing.
2. Add an `LLMProviderType`, register defaults in `ProviderRegistry.with_defaults()` and handle the type in
   `models/factory.py:create_provider`; extend `infer_provider_name` if model names identify it.
3. Add prices to `models/usage.py:DEFAULT_PRICES` and model IDs to `models/defaults.py`.

### A new vector store

Implement `VectorStore` and add it to `memory/factory.py` (`BACKENDS`, `create_vector_store`) and to
`AgentFactory._BACKEND_MODULES`.

### A new sandbox

Implement `CodeSandbox` (set `network_enabled`) and select it in `execution/factory.py:make_sandbox`.

## Commits

Small, focused commits with a message that says what changes for the user and why. Run the unit tests and the UI
type check before committing.
