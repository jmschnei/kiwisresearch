# 🤖 Agents API Reference

Package `kiwis.agents`: the seven research agents, their base class and the helpers that check what the models
write against what the experiment really measured.

The guiding rule: **numbers, verdicts and references come from code, never from a model.** Models write text and
code; the metrics are parsed from the experiment output, statistics and the hypothesis verdict are computed, the
results table is built from the measured values, and only references actually retrieved may be cited.

---

## Base classes — `agents/base.py`

### `AgentState(str, Enum)`
`PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `RETRY`.

### `AgentOutput` (dataclass)

| Field | Type | Description |
|-------|------|-------------|
| `agent_name` | `str` | Name of the agent instance |
| `state` | `AgentState` | Final state |
| `data` | `dict` | Short summary of what the agent produced (stored in `PipelineState.step_outputs`) |
| `metadata` | `dict` | E.g. the model used |
| `error` | `str \| None` | Error message, if any |

`to_dict()`, `to_json()`.

### `AgentContext` (dataclass)

The fields an agent reads and writes: `research_topic`, `hypothesis`, `literature_review`, `experiment_plan`,
`execution_results`, `analysis`, `paper_draft`, `review_feedback`, `references`, `revision_round`, `paper_history`,
`artifacts`. In the pipeline the agents receive the `PipelineState` itself, which has the same fields (see
[Orchestrator](orchestrator.md#pipelinestate-dataclass)).

### `BaseAgent` (ABC)

```python
class BaseAgent(ABC):
    ROLE: str = ""
    DESCRIPTION: str = ""

    def __init__(self, name: str | None = None)           # default name "<ROLE>-agent"
    async def execute(self, context) -> AgentOutput       # abstract
    def _get_system_prompt(self) -> str
    def _log_event(self, event: str, details: dict | None = None)   # logs to "kiwis.agent.<name>"
    def _report(self, event: str, **data)   # calls self.progress(event, **data) if the pipeline set it
    @classmethod
    def get_role(cls) -> str
```

All built-in agents take `llm_provider` and `model_config` (`ModelConfig`). Without a provider they still complete
and write placeholders, so the pipeline can be exercised offline.

---

## Agent overview

| Agent | Role | Default temperature | Reads | Writes |
|-------|------|---------------------|-------|--------|
| `IdeationAgent` | `ideation` | 0.7 | topic | `hypothesis` |
| `LibrarianAgent` | `librarian` | 0.2 | topic | `literature_review`, `references`, `artifacts["literature_papers"]` |
| `ExperimentArchitectAgent` | `experiment_architect` | 0.4 | hypothesis, literature summary | `experiment_plan` |
| `EngineerAgent` | `engineer` | 0.2 | hypothesis, plan | `execution_results`, `artifacts["experiment_code"]` |
| `DataAnalystAgent` | `data_analyst` | 0.3 | hypothesis, execution results | `analysis` |
| `WriterAgent` | `writer` | 0.4 | everything above, `review_feedback` when revising | `paper_draft`, `paper_history`, files |
| `ReviewerAgent` | `reviewer` | 0.1 | paper, results, analysis, references | appends to `review_feedback` |

Model, provider, temperature and max tokens are configured per agent (see [Config](config.md#agents)).

---

## IdeationAgent — `ideation_agent.py`

Proposes 3–5 hypotheses for the topic and selects one. Every hypothesis must be **one comparison a single experiment
can confirm or refute**: *"&lt;proposed method&gt; achieves better &lt;metric&gt; than &lt;baseline&gt; on
&lt;dataset&gt;"*, implementable on a CPU with numpy / pandas / scipy / scikit-learn only.

- Asks for JSON with `hypotheses` (`title`, `hypothesis`, `proposed_method`, `baseline`, `metric`, `dataset`,
  `motivation`, `feasibility`, `novelty`, `risk_level`), `top_hypothesis_index` and `rationale`.
- If the selected hypothesis is not a comparison (`is_comparative`), the agent takes, in this order: another
  comparative candidate from the list, one built from the selected hypothesis' structured fields (`from_parts`), or a
  reformulation by the model; failing all, the selected one unchanged (`hypothesis_form: "not_comparative"`).
- The metric must fit the task: accuracy, F1 or ROC-AUC for a class or label, MAE or RMSE for a number. When topic or
  hypothesis name a classification (classification, detection, fraud, sentiment, digit...) and neither names a
  regression or forecast, `fit_metric` replaces "lower/better MAE, RMSE or MSE" in the hypothesis with
  "higher accuracy".
- The dataset must be a public dataset of exactly the topic's task, with its labels (fraud labels for fraud
  detection, not credit risk). With internet access and dataset discovery on, the prompt also lists the verified
  verified datasets found for the topic, to prefer if they fit: otherwise the model names a dataset from memory
  (German Credit for a credit-card fraud topic). The search (the engineer's `find_datasets`) starts from the dataset
  names given for the topic by the **engineer's** model (`suggest_dataset_names`, shared with the engineer; the factory
  passes it as `dataset_namer`), because the topic's words alone found a synthetic time series for an intrusion topic
  and the 3B ideation model answered "ESOL, Adult, German Credit" for a fraud topic. Recorded in `execution_results`:
  `ideation_dataset_search_names`, `ideation_dataset_candidates`.
- `data`: `hypotheses`, `rationale`, `selected_hypothesis`, `hypothesis_form` (how the final text was obtained).

Skipped when the run is started with a hypothesis.

---

## LibrarianAgent — `librarian_agent.py`

```python
LibrarianAgent(llm_provider=None, model_config=None, vector_store=None, top_k_related=10)
```

1. Searches **arXiv** and **Semantic Scholar** in parallel (10 results each). A failing source is reported in
   `data["sources"]` (`{"ok", "papers", "error"}`) instead of failing the phase; Semantic Scholar is rate-limited
   without `SEMANTIC_SCHOLAR_API_KEY`.
2. With a vector store: indexes the new papers and recalls up to `top_k_related` related papers saved by earlier
   runs (`source: "vector_store"`). Never raises.
3. Builds the **reference list** (`papers.references.build_references`, at most 40) — the only keys the writer may cite.
4. Asks the model for a state-of-the-art review citing those keys (`summary`, `papers`, `gaps`, `key_findings`).

`data`: `num_papers_found`, `num_references`, `sources`, `num_related_from_memory`, `summary`, `gaps_identified`.
`_search_arxiv(query, max_results)` is also used by the API's `/search/suggest`.

---

## ExperimentArchitectAgent — `experiment_architect_agent.py`

Designs the experiment for the hypothesis: `methodology`, `datasets`, `baselines`, `metrics`, `hyperparameters`,
`code_structure`, `reproducibility`. `data`: `methodology_summary`, `num_datasets`, `num_baselines`, `metrics`.

---

## EngineerAgent — `engineer_agent.py`

```python
EngineerAgent(llm_provider=None, model_config=None, sandbox=None, max_debug_iterations=3, dataset_finder=None)
```

Writes **one self-contained Python script**, runs it in the sandbox and fixes it until the run is good.

### The script contract (system prompt)

- Only the standard library, numpy, pandas, scipy and scikit-learn; CPU; a few minutes. Unavailable methods are
  replaced by the closest equivalent (XGBoost → HistGradientBoosting, CNN/LSTM → MLP, embeddings → TF-IDF + SVD).
- Prints `DATA_SOURCE: <name and URL, or "synthetic">`.
- Metric names `<split>_<metric>_<method>`, with `proposed`, `baseline[_<name>]`, `ablation_<name>`.
- Repeats split/train/evaluate for **5 seeds** (at least 3) and prints `SEED_RESULTS: {...}` per seed, then one
  `RESULTS_JSON: {...}` line with the means. No p-values (computed by the system), no figures.
- **Offline** (`sandbox.network_isolated: true`): synthetic data or a bundled scikit-learn dataset.
  **Online**: real public data — the verified datasets if any were found, otherwise OpenML (`read_openml`), MoleculeNet,
  UCI, raw GitHub files; every file downloaded with `fetch(url)`, which resumes an interrupted download in the next
  attempt (see `DATA_LOADER` in [execution](execution.md)); print the columns after loading and never guess column
  names.

### Dataset discovery (online only)

With a `dataset_finder` (wired when the sandbox has network access and `sandbox.dataset_discovery` is on), the model
first names well-known benchmark datasets for the hypothesis; those names are searched on OpenML and Hugging Face and
only **verified** candidates (they download and have columns) are offered to the script, with their loading code.
They are recorded in `execution_results["dataset_candidates"]` / `["dataset_search_names"]`.

### Run → check → fix loop

After every run `_problem()` decides what still has to be fixed, and the model gets the script, the output and that
problem (with hints for known errors, `error_hints`: string targets or features, categories unseen in training, labels and predictions from different splits, rare classes, missing values, a
filter that kept no rows, missing packages...). Up to `max_debug_iterations` (3) fixes:

| Problem | When |
|---------|------|
| The run failed | Error, timeout (`timeout_hint` says whether the script stopped before the data loaded — a slow download: use `fetch`, or, if a `fetch` download was still running, keep the same call because it resumes — or while training, from what it printed) |
| Synthetic data although internet is available | Once; the message differs if the real data loaded but later code failed, if the download failed, or if verified datasets exist |
| All methods gave identical results | Twice: the message explains that rescaling or reweighting features does not change a tree model; the second one adds that the previous change did not change any result |
| Implausible metrics (`implausible_metrics`) | Once: ROC-AUC < 0.4 (inverted anomaly scores), accuracy/F1/AUC exactly 1.0 (label leakage) |
| Fewer than 3 seeds, or seeds that change nothing | Once |
| Accuracy as the only metric (`accuracy_only`), or F1/precision/recall averaged with `'weighted'` or `'micro'` (`majority_averages`, read from the code) | Once: report the positive class's F1 (`average='binary'`; `'macro'` for several classes) |
| One method has the same value in every seed while the others vary (`constant_methods`) | Once: the method ignores the seed or predicts a single class |

If a later fix breaks a script that had worked, the last successful run is kept (`kept_earlier_run`).

### `execution_results`

| Key | Description |
|-----|-------------|
| `status` | `success`, `completed_after_debug`, `failed`, `no_code`, `not_run` |
| `debug_iterations` | Number of fixes |
| `stdout` / `stderr` | Last 5000 characters |
| `metrics` | Final metrics: means over the seeds (plus `RESULTS_JSON` values), or the `name: value` lines of a single run |
| `per_seed`, `metric_stats` | Per-seed values and `{mean, std, n}` per metric (`agents/statistics.py`) |
| `data_sources` | `DATA_SOURCE` lines; without one, the verified dataset whose columns the script printed |
| `network` | Whether the sandbox had internet access |
| `attempts` | Every script run: `attempt`, `code`, `status`, `seconds`, `stdout`, `stderr`, `problem` (sent to the next fix), `used` |
| `kept_earlier_run` | Set when the results come from an earlier successful run |
| `reproducibility` | Script SHA-256, seeds, sandbox, environment and hashed data files (see [Execution](execution.md)) |

---

## DataAnalystAgent — `data_analyst_agent.py`

Without results (`has_results` is false) it writes an honest "no results" analysis without calling the model.
Otherwise it gives the model computed facts — the **ranking** of methods per metric (`metric_ranking`), the
**statistics** over the seeds (`statistics_note`), the **hypothesis verdict** (`hypothesis_verdict_note`) and the
data actually used (`data_source_note`: the verified dataset the script loaded, not the script's own label) — and asks for conclusions, limitations and recommendations using only those
numbers. Comparison sentences contradicted by the numbers they quote are rewritten (`comparison_check`), and
conclusions or limitations that claim "no variance" while the seeds do vary are rewritten (`fix_variance_claims`: a tie
between the methods in every seed is not a lack of variance). Both are listed in `analysis["corrected_conclusions"]`.
When both methods got the same value in every seed, `hypothesis_outcome` reports that instead of a t-test with p = 1,
and `statistics_note` says that the seeds vary but the difference between the methods is zero.

`analysis`: `results_available`, `statistical_summary`, `conclusions`, `corrected_conclusions`, `limitations`,
`recommendations`, `visualization_code`, `analysis_raw`.

### Module functions (also used by the writer, the reviewer and the API)

| Function | Description |
|----------|-------------|
| `has_results(results)` | The run completed and printed something |
| `hypothesis_outcome(metrics, hypothesis, runs)` | Verdict per metric kind (proposed vs. best baseline, paired t-test over the seeds): `{"verdict", "detail", "significance_tested", "comparisons"}`; `None` if the proposed method cannot be identified |
| `metric_roles(metrics, hypothesis)` | Per metric: `kind`, `lowerIsBetter`, `role` (`proposed` / `baseline` / `ablation`), `best` |
| `identical_variants(metrics)` | Metric kinds where every method has the same value |
| `proposed_copies(metrics)` | Methods whose results equal the proposed method's |
| `same_in_every_seed(runs)` | The seeds vary, but in every seed all methods got the same value |
| `fix_variance_claims(items, results)` | Rewrites "no variance" statements when the seeds vary; returns `(items, [{original, corrected}])` |
| `metric_ranking`, `statistics_note`, `hypothesis_verdict_note`, `data_source_note` | The computed facts as prompt text |

Verdicts: `supported`, `not_significant` (better on average, p ≥ 0.05), `not_supported`, `mixed`, `inconclusive`.
The proposed method is recognised by `proposed` / `ours` in the metric name or, failing that, by the method named in
the hypothesis. Metric kinds and directions come from the name (`mae`, `rmse`, `loss` … lower is better;
`accuracy`, `f1`, `auc`, `r2` … higher is better).

### `statistics.py`

`parse_seed_results(stdout)`, `summarize(runs)` (mean, sample std, n), `paired_test(a, b)` (two-sided paired t-test,
implemented without scipy), `seeds_vary(runs)`, `constant(values)`, `paired_values(runs, a, b)`; `ALPHA = 0.05`,
`MIN_SEEDS = 3`.

---

## WriterAgent — `writer_agent.py`

```python
WriterAgent(llm_provider=None, model_config=None, output_dir=None)
```

Writes the paper as JSON (`title`, `abstract`, `sections`, …) and turns it into LaTeX. After the model has written:

1. `normalize_paper` — repairs the structures small models produce.
2. **Results table** built from the measured metrics (`_results_tables`), never from the model.
3. **Hypothesis claims** — sentences presenting the hypothesis as a finding when the computed verdict does not support
   it are replaced (`paper_draft.content.hypothesis_fixes`).
4. **Dataset names and sizes** — the prompt carries the measured dataset facts (`papers.dataset_check.facts_note`:
   name, URL, rows and columns, split sizes). Afterwards the dataset named by the hypothesis is replaced by the one
   actually used (`fix_dataset_mentions`), and in the experiment sections the names of verified datasets the run did not
   load and sentences stating a dataset size the run did not measure are replaced (`fix_dataset_facts`); both go to
   `dataset_fixes`.
5. **Models** — the prompt lists the models the code really trains (`papers.method_check.models_note`); model
   families the paper attributes to the experiment but the code never uses (typically the plan's LightGBM when the
   script used a random forest) are recorded in `method_mismatches` and passed to the reviewer as ground truth.
6. **Citations** — the model's bibliography is discarded; citations to unknown keys are removed and the affected
   sentences reworded (`papers.references.check_citations`, `citation_report`).

Then it writes `paper.tex`, `paper_draft.json`, a versioned copy `paper_v<n>.tex` / `paper_draft_v<n>.json`,
`references.bib`, and compiles `paper.pdf` with `pdflatex` (two passes) when available.

**Revisions**: when `review_feedback` exists and `revision_round > 0`, the writer gets the reviewer's weaknesses and
required changes and returns a revised paper with `revision_notes`. An unparseable revision keeps the previous version.

`data`: `title`, `sections_written`, `num_tables`, `version`, `citations`, `revision`, `latex_compiled`, `pdf_available`.

---

## ReviewerAgent — `reviewer_agent.py`

An adversarial NeurIPS/ICML-style review over five criteria (methodology, novelty, reproducibility, writing,
ethics). Besides the paper it receives the **facts** of the experiment (results or their absence, ranking, statistics,
verdict, data used and its measured sizes, the models in the code and any method mismatch) so it can catch a paper that contradicts them, a report of **cited claims checked against the
abstracts** of the cited papers (`papers.citation_verifier`), and the previous round's required changes.

Review JSON: `overall_verdict`, `strengths`, `weaknesses` (`category`, `severity` fatal/major/minor, `description`, …),
`required_changes`, `decision_rationale`, `confidence`. An unparseable reply is kept as `review_text` with verdict
`unparsed`. Scores and the accept/revise decision are computed in `orchestrator/review_loop.py`.

`data`: `verdict`, `num_weaknesses`, `fatal_issues`, `required_changes`.

---

## Parsing helpers — `agents/parsing.py`

Tolerant parsing of model output (small local models often wrap JSON in prose, truncate it or think aloud):
`strip_thinking`, `extract_json` (first JSON object, repairs LaTeX escapes and closes truncated JSON), `chat_json`
(asks once more for JSON when required keys are missing), `extract_code`, `drop_truncated_tail`, `normalize_paper`,
`clean_repetition`, `as_text`.

---

## Writing a custom agent

```bash
kiwis generate statistician -o src/kiwis/agents
```

creates a `BaseAgent` subclass to fill in. See [Contributing](../contributing.md) for registering it and adding it
to the pipeline.
