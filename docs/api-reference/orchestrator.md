# 🎼 Orchestrator API Reference

Package `kiwis.orchestrator`: the research pipeline, the factory that builds the agents, the peer-review loop rules
and a (currently unused) message bus.

---

## `PipelinePhase(str, Enum)` — `orchestrator/pipeline.py`

| Value | Agent | Description |
|-------|-------|-------------|
| `HYPOTHESIS` | `IdeationAgent` | Generate testable hypotheses (skipped when a hypothesis is given) |
| `LITERATURE` | `LibrarianAgent` | Search arXiv / Semantic Scholar, build the literature review and the references |
| `EXPERIMENT_DESIGN` | `ExperimentArchitectAgent` | Methodology, datasets, baselines, metrics |
| `EXECUTION` | `EngineerAgent` | Write the experiment script and run it in the sandbox, fixing it if needed |
| `ANALYSIS` | `DataAnalystAgent` | Interpret the results, compute the hypothesis verdict |
| `PAPER_WRITING` | `WriterAgent` | Write the paper (LaTeX), compile the PDF |
| `PEER_REVIEW` | `ReviewerAgent` (+ `WriterAgent`) | Review → revise → review loop |
| `REVISION` | — | Reserved; revisions run inside `PEER_REVIEW` |
| `COMPLETE` | — | Set when the pipeline has finished |

---

## `PipelineState` (dataclass)

The state shared by every phase. Agents receive it as their context (`agent.execute(state)`) and write their results
into it; it is what `state.json` contains.

| Field | Type | Description |
|-------|------|-------------|
| `research_topic` | `str` | Topic of the run |
| `phase` | `PipelinePhase` | Current phase |
| `current_step`, `total_steps` | `int` | Progress (index of the current node, number of nodes) |
| `hypothesis` | `str` | The hypothesis being tested |
| `literature_review` | `dict` | Summary, papers, research gaps |
| `experiment_plan` | `dict` | Methodology, datasets, baselines, metrics |
| `execution_results` | `dict` | Status, stdout/stderr, `metrics`, `metric_stats`, `per_seed`, `data_sources`, `dataset_candidates`, `attempts`, … (see the EngineerAgent section in [Agents](agents.md)) |
| `analysis` | `dict` | Conclusions, limitations, recommendations, hypothesis verdict, corrected conclusions |
| `paper_draft` | `dict` | Paper content (JSON), `latex_path`, `pdf_path`, `citation_report`, automatic fixes |
| `review_feedback` | `list[dict]` | One review per round |
| `references` | `list[dict]` | Real references retrieved by the librarian (the only keys the writer may cite) |
| `revision_round` | `int` | 0 = first draft; *n* = *n*-th revision |
| `paper_history` | `list[dict]` | One entry per paper version |
| `step_outputs` | `dict[str, dict]` | `AgentOutput.to_dict()` per role (`reviewer_round_2`, `writer_revision_1`, …) |
| `artifacts` | `dict[str, str]` | Name → path of generated files |
| `timeline` | `list[dict]` | `{phase, step, status, duration_seconds, timestamp}` per attempt |
| `errors` | `list[dict]` | `{node, phase, error, attempts}` for phases that failed |

```python
state.log_step(phase, step, status, duration)   # append to the timeline ("success" | "retry" | "failed")
state.to_dict() -> dict
PipelineState.from_dict(d) -> PipelineState     # unknown keys are ignored (old state.json files still load)
```

---

## `PipelineNode` (dataclass)

One node of the DAG: `name`, `phase`, `func` (async, receives the state), `depends_on: list[PipelinePhase]`,
`max_retries` (default 2).

`await node.execute(state)` runs `func` up to `max_retries + 1` times with exponential backoff (1 s, 2 s, 4 s … capped
at 10 s), logs every attempt in the timeline and, when every attempt fails, appends to `state.errors` and re-raises.

---

## `ResearchPipeline`

```python
ResearchPipeline(settings=None, agent_factory=None, sandbox=None)
```

| Parameter | Description |
|-----------|-------------|
| `settings` | `Settings`; used for the review-loop limits and, without `agent_factory`, to build the agents |
| `agent_factory` | `Callable[[role], agent]`; default `AgentFactory(settings, sandbox).create` |
| `sandbox` | `CodeSandbox` for the engineer; an `IsolatedSandbox` is created if none is given |

### Building and running

```python
pipeline = ResearchPipeline(settings=settings, agent_factory=factory.create, sandbox=sandbox)
pipeline.build_default_pipeline()             # the 7 nodes below
state = await pipeline.run("topic", hypothesis="")
```

| Node | Phase | Depends on |
|------|-------|------------|
| `generate_hypothesis` | `HYPOTHESIS` | — |
| `conduct_literature_review` | `LITERATURE` | `HYPOTHESIS` |
| `design_experiment` | `EXPERIMENT_DESIGN` | `LITERATURE`, `HYPOTHESIS` |
| `execute_experiment` | `EXECUTION` | `EXPERIMENT_DESIGN` |
| `analyze_results` | `ANALYSIS` | `EXECUTION` |
| `write_paper` | `PAPER_WRITING` | `ANALYSIS` |
| `peer_review` | `PEER_REVIEW` | `PAPER_WRITING` |

`run()` executes the nodes in topological order. A phase whose agent does not finish `COMPLETED` raises (the engineer
may also finish `FAILED`: a failed experiment still goes on to analysis and writing, which then report it as
untested). When a node fails after its retries, `run()` raises; the state reached so far stays in `pipeline.state`.

Other methods:

| Method | Description |
|--------|-------------|
| `add_node(name, phase, func, depends_on=None, max_retries=2)` | Add a node; returns the pipeline (chainable) |
| `await rerun_phase(phase)` | Re-run one phase on the current state (the dashboard's "re-run step") |
| `add_listener(callback)` | Sync callback receiving events: `step_started`, `step_finished`, `step_failed`, `step_skipped`, `step_progress` (an agent's `event` from inside a step, e.g. the engineer's `attempt_started` / `attempt_finished` / `fixing`), `review_round`, `review_decision`, `revision_started`, `revision_finished` |
| `pause()` / `resume()` / `paused` | Pause before the next node starts (a running node finishes) |
| `state` | The current `PipelineState` |
| `phases` | Phases in execution order |

### Peer-review loop

`peer_review` runs at most `pipeline.peer_review_critique_rounds` reviews (minimum 1). After each review
`review_loop.decide()` either stops or asks the writer for a revision and reviews again. Starting a fresh draft
(`write_paper`) resets `revision_round`, `review_feedback` and `paper_history`.

---

## `review_loop` — `orchestrator/review_loop.py`

| Function | Description |
|----------|-------------|
| `category_scores(review)` | Score per criterion (`methodology`, `novelty`, `reproducibility`, `writing`, `ethics`): 10 minus the severity penalties of its weaknesses (fatal 4, major 2, minor 1) |
| `overall_score(review)` | Mean of the criterion scores (0–10) |
| `verdict_of(review)` | Normalized `overall_verdict` |
| `is_actionable(review)` | The review has weaknesses, required changes or a known verdict (otherwise revising would be pointless) |
| `is_accepted(review, threshold)` | Verdict *accept* / *weak accept*, or `score/10 >= threshold` (`pipeline.auto_submit_threshold`); never with a fatal weakness open |
| `decide(review, round_no, max_rounds, threshold)` | `ReviewDecision(revise, reason, score, verdict)`; `reason` ∈ `not_actionable`, `accepted`, `max_rounds`, `needs_revision` |
| `round_summary(review, round_no)` | Compact JSON summary used by the API |

---

## `AgentFactory` — `orchestrator/agent_factory.py`

```python
AgentFactory(settings=None, sandbox=None, usage_tracker=None, output_dir=None)
factory.create(role)   # role: AgentRole or its value ("ideation", "engineer", ...)
```

For each role it reads the agent's configuration (model, provider, temperature, max tokens), takes the provider from a
shared `ProviderPool` and wraps it in a `MeteredProvider` that records token usage in `usage_tracker` and writes the
LLM transcripts to `<output_dir>/llm/`. Role-specific wiring:

| Role | Extra |
|------|-------|
| `librarian` | `vector_store` — the literature memory (`memory.*`); embeddings from OpenAI when a key is set, else `providers.ollama.embedding_model`, else the store's default. `None` if disabled or the backend library is missing |
| `writer` | `output_dir` — where the `.tex` / `.pdf` are written |
| `engineer` | `sandbox`; and `dataset_finder` (`execution.dataset_discovery.find_datasets`) when the sandbox has network access and `sandbox.dataset_discovery` is on |

The provider is chosen by `provider` in the agent config, or inferred from the model name (`infer_provider_name`); a
model written `ollama/<name>` runs on Ollama.

---

## `AgentSwarm` / `Message` — `orchestrator/swarm.py`

A simple in-memory message bus (`register_agent`, `broadcast`, `send`, `update_shared_state`, `get_shared_state`,
`clear_state`). It is exported by `kiwis.orchestrator` but **the pipeline does not use it**: the agents exchange data
through `PipelineState`. It is kept for custom multi-agent experiments.
