"""Engineer Agent (Coder, Executor, Debugger).

Writes Python scripts, runs experiments, analyzes tracebacks, and fixes bugs iteratively.
"""

from __future__ import annotations

import json
import logging
import os
import re
from .base import AgentContext, AgentOutput, AgentState, BaseAgent
from ..models.defaults import DEFAULT_MODEL
from .parsing import extract_code, strip_thinking
from .statistics import MIN_SEEDS, parse_seed_results, seeds_vary, summarize

logger = logging.getLogger(__name__)


class EngineerAgent(BaseAgent):
    ROLE = "engineer"
    DESCRIPTION = (
        "You are the Engineering agent. You write production-quality Python code for experiments, "
        "execute them in a sandbox, analyze any errors or tracebacks, and iteratively fix bugs until "
        "the experiment runs successfully."
    )

    SYSTEM_PROMPT = """You are the Engineer Agent for a scientific research system. You write one self-contained
Python script that runs the experiment, and you fix it when it fails.

The script runs in a sandbox with these hard limits:
{environment}
- Available libraries ONLY: Python standard library, numpy, pandas, scipy, scikit-learn.
  There is no torch, tensorflow, jax, xgboost, lightgbm, rdkit or torch_geometric, and packages cannot be installed
  (no pip): implement models with numpy / scikit-learn. If the hypothesis names a method that is not available, use
  the closest available equivalent (XGBoost -> HistGradientBoostingClassifier/Regressor, CNN/LSTM/transformer ->
  MLPClassifier/MLPRegressor, embeddings -> TfidfVectorizer + TruncatedSVD), say so in a comment, and still name its
  metrics `..._proposed` / `..._baseline_<name>` so the comparison of the hypothesis is reported.
- CPU only, limited memory, and a time limit of a few minutes: keep data small and training short.

Script requirements:
- Compare the proposed method against at least one baseline on the same data split; set random seeds.
- Print one line `DATA_SOURCE: <dataset name and URL, or "synthetic">` describing the data actually used.
- Print each final metric on its own line as `name: value` (for example `test_mae_proposed: 0.4123`), named
  `<split>_<metric>_<method>` where <method> is `proposed` for the method of the hypothesis, `baseline` for the
  baseline (`baseline_<short name>` if there are several, e.g. `test_mae_baseline_rf`) and `ablation_<short name>`
  for ablations. Report every method you train, including baselines that beat the proposed one.
- Repeat the whole split/train/evaluate procedure for 5 seeds (0-4; seed both the data split and the models) so the
  results have a variance. After each repetition print one line
  `SEED_RESULTS: {"seed": 0, "test_mae_proposed": ..., "test_mae_baseline_rf": ...}` (json.dumps, same metric names
  for every seed and every method). Keep each repetition short: if time is tight use a smaller model or fewer epochs,
  never fewer than 3 seeds. Statistics over the seeds are computed by the system: do not compute p-values yourself.
- At the end print exactly one line `RESULTS_JSON: {...}` with the mean of each metric over the seeds (flat JSON).
- Classification metrics: for a binary target report F1/precision/recall of the positive (minority) class
  (`average='binary'`, label 1 = fraud/attack/positive); for several classes use `average='macro'`. Never
  `average='weighted'` or `'micro'`: on imbalanced data they mostly measure the majority class.
- Do not plot or save figures: they are not used, and plotting code only makes the script longer.
- Never invent numbers: every reported value must be computed by the script.

Answer with the complete script in ONE fenced code block that starts with a line containing only ```python, and
nothing else."""

    OFFLINE = """- NO network access: nothing can be downloaded (no dataset downloads, no URLs, no APIs).
- Data: generate a synthetic dataset with numpy (fixed random seed) that mimics the real setting, or use a
  dataset bundled with scikit-learn that needs no download (load_diabetes, load_breast_cancer, load_wine, load_iris,
  load_digits). State in a comment which real dataset the synthetic data stands in for."""

    ONLINE = """- Internet access is available: use REAL public data. If the request lists VERIFIED DATASETS, use one of them with
  its exact loading code and column names. Otherwise get the dataset named in the plan (or the closest public
  equivalent), preferring sources you can address by name over guessed URLs:
  * OpenML: call read_openml(<dataset id>) (the id in www.openml.org/d/<id>, e.g. 554 = mnist_784) from the helpers
    below (do NOT use sklearn.datasets.fetch_openml: its ARFF parser fails in this sandbox; the old data/get_csv URL
    no longer exists).
  * direct files from stable hosts: MoleculeNet/DeepChem CSVs under
    https://deepchemdata.s3-us-west-1.amazonaws.com/datasets/ (e.g. delaney-processed.csv, SAMPL.csv, lipo.csv,
    BBBP.csv, tox21.csv.gz), UCI files under https://archive.ics.uci.edu/, raw GitHub files of well-known repos.
  Downloads are slow here (about 0.3 MB/s): copy these helpers into the script and download every file with
  fetch(url), e.g. pd.read_csv(fetch(url)). fetch keeps the file under ./data/ and resumes an interrupted download in
  the next run, so a large file arrives over several attempts; pd.read_csv(url) starts again from zero every time.
{data_loader}
  URLs in the plan may be wrong: do not trust them blindly. Never use APIs that need keys or logins.
- Download with fetch(url) (the `requests` package is NOT installed).
- Right after loading, print the shape and `list(df.columns)`. Never guess column names: pick them from the printed
  columns (match by substring, e.g. the column whose name contains "measured" or "solubility"), or use the numeric
  columns directly.
- Prepare real data defensively: encode a string target to integers (LabelEncoder); handle numeric and
  string/categorical feature columns separately (ColumnTransformer: imputer for numbers, OrdinalEncoder for strings);
  subsample large datasets to at most ~20000 rows right after loading (memory and time are limited), with a fixed
  seed (df.sample(n=20000, random_state=0)): an unseeded subsample gives different data, and results, on every run.
- If the data needs domain tooling that is not installed (e.g. SMILES parsing without rdkit), derive simple
  features with pandas/numpy (string lengths, character counts) or use the numeric columns the file already has.
- If the download fails, print the error and fall back to synthetic data, and say so in DATA_SOURCE. Put only the
  download in that try/except: an error in the preprocessing (e.g. a wrong column name) must be fixed, not hidden."""

    def __init__(self, llm_provider=None, model_config=None, sandbox=None, max_debug_iterations: int = 3,
                 dataset_finder=None):
        super().__init__("engineer-agent")
        self._llm = llm_provider
        self._model_config = model_config
        self._sandbox = sandbox
        self._bug_count = 0
        self._max_debug_iterations = max_debug_iterations
        # async (plan, topic, hypothesis) -> [DatasetCandidate]; used only with internet access
        self._dataset_finder = dataset_finder
        self._datasets_block = ""
        self._candidates: list = []  # verified DatasetCandidate objects of this run

    @property
    def network(self) -> bool:
        """Whether the sandbox lets generated code reach the internet (``sandbox.network_isolated: false``)."""
        return bool(getattr(self._sandbox, "network_enabled", False))

    def system_prompt(self) -> str:
        from ..execution.dataset_discovery import DATA_LOADER
        online = self.ONLINE.replace("{data_loader}", f"```python\n{DATA_LOADER}\n```")
        return self.SYSTEM_PROMPT.replace("{environment}", online if self.network else self.OFFLINE)

    async def _ask(self, prompt: str) -> str:
        from ..models.base import ChatMessage, ModelConfig
        config = self._model_config or ModelConfig(model_name=DEFAULT_MODEL, temperature=0.2)
        msgs = [ChatMessage(role="system", content=self.system_prompt()), ChatMessage(role="user", content=prompt)]
        return strip_thinking((await self._llm.chat(msgs, config)).content)

    async def execute(self, context: AgentContext) -> AgentOutput:
        self.state = AgentState.RUNNING
        self._bug_count = 0
        self._asked_for_real_data = False
        self._asked_for_distinct_methods = 0
        self._asked_for_seeds = False
        self._asked_for_sane_metrics = False
        self._asked_for_class_metrics = False
        self._asked_for_seeded_methods = False
        self._candidates = []
        plan = context.experiment_plan or {}
        metrics = [m.get("name") if isinstance(m, dict) else str(m) for m in (plan.get("metrics") or [])]

        data_note = ("download the real data" if self.network
                     else "NOT downloadable here - simulate them or use a bundled scikit-learn dataset")
        self._datasets_block = await self._find_datasets(context, plan)
        prompt = f"""Implement this experiment as a single runnable Python script.

Hypothesis: {context.hypothesis or "No hypothesis"}

Methodology: {json.dumps(plan.get("methodology", {}), indent=2, default=str)[:2000]}
Datasets in the plan ({data_note}):
{json.dumps((plan.get("datasets") or [])[:3], indent=2, default=str)[:1200]}
Baselines: {json.dumps((plan.get("baselines") or [])[:3], default=str)[:600]}
Metrics to report: {json.dumps(metrics)}

The script must: load or build the data, print DATA_SOURCE, implement the proposed method and the baseline(s), train, evaluate on a held-out
split, print the metrics, the SEED_RESULTS lines and the RESULTS_JSON line (no figures)."""
        if self._datasets_block:
            prompt += "\n\n" + self._datasets_block

        results = context.execution_results
        code = extract_code(await self._ask(prompt)) if self._llm else None
        if not code:
            results.update(status="no_code", error="The model did not return a Python script.")
        elif not self._sandbox:
            results.update(status="not_run", error="No sandbox configured.")
            context.artifacts["experiment_code"] = code
        else:
            result = await self._run_script(code, 1)
            attempts = [_attempt_record(1, code, result)]  # every script run, for the dashboard
            good = (code, result, 1) if result.status.name == "SUCCESS" else None  # last run that worked
            while self._bug_count < self._max_debug_iterations:
                asked = self._asked_flags()
                problem = self._problem(result, code)
                if not problem:
                    break
                attempts[-1]["problem"] = problem[-3000:]
                self._report("fixing", attempt=len(attempts), kind=self._problem_kind(result, asked))
                fixed = await self._debug_and_fix(code, result, problem)
                if not fixed:
                    self._report("no_fix", attempt=len(attempts))
                    break
                code = fixed
                result = await self._run_script(code, len(attempts) + 1)
                attempts.append(_attempt_record(len(attempts) + 1, code, result))
                if result.status.name == "SUCCESS":
                    good = (code, result, len(attempts))
            used = len(attempts)
            if result.status.name != "SUCCESS" and good is not None:
                # an improvement request (real data, distinct methods, seeds) broke a script that worked: keep that one
                code, result, used = good
                self._report("kept_earlier_run", attempt=used)
                results["kept_earlier_run"] = ("A later fix attempt failed; the results come from the last run that "
                                               "completed successfully.")
            attempts[used - 1]["used"] = True
            results["attempts"] = attempts
            self._store_result(results, result)
            from ..execution.reproducibility import experiment_record
            results["reproducibility"] = await experiment_record(code, results, self._sandbox)
            context.artifacts["experiment_code"] = code
            for path in result.artifacts:
                context.artifacts[os.path.basename(path)] = path

        self.state = AgentState.COMPLETED
        self.output = AgentOutput(
            agent_name=self.name,
            state=AgentState.COMPLETED,
            data={
                "bug_count": self._bug_count,
                "experiment_status": results.get("status", "unknown"),
                "metrics": results.get("metrics", {}),
                "artifacts_generated": len([a for a in context.artifacts.values()
                                            if isinstance(a, str) and a.endswith((".png", ".csv", ".json"))]),
            },
        )
        return self.output

    async def _run_script(self, code: str, attempt: int):
        """Run the script in the sandbox, reporting the start and the outcome of this attempt."""
        self._report("attempt_started", attempt=attempt)
        result = await self._sandbox.execute_python(code, filename="experiment.py")
        lines = (result.stdout or "").strip().splitlines()
        self._report("attempt_finished", attempt=attempt, status=result.status.name.lower(),
                     seconds=round(result.execution_time_seconds, 1),
                     downloading=bool(lines) and lines[-1].startswith("downloading "))
        return result

    _ASKED = {"_asked_for_real_data": "real_data", "_asked_for_distinct_methods": "identical_methods",
              "_asked_for_sane_metrics": "implausible_metrics", "_asked_for_seeds": "seeds",
              "_asked_for_class_metrics": "majority_average", "_asked_for_seeded_methods": "constant_method"}

    def _asked_flags(self) -> dict:
        return {flag: getattr(self, flag, False) for flag in self._ASKED}

    def _problem_kind(self, result, before: dict) -> str:
        """Which check ``_problem`` raised: the run's status if it failed, else the check whose flag it just set."""
        if result.status.name != "SUCCESS":
            return result.status.name.lower()
        return next((kind for flag, kind in self._ASKED.items() if getattr(self, flag, False) != before[flag]),
                    "other")

    async def _find_datasets(self, context: AgentContext, plan: dict) -> str:
        """Search public catalogues for real datasets (internet access only) and return the prompt block listing the
        verified ones; they are also recorded in ``execution_results["dataset_candidates"]``."""
        if not (self.network and self._dataset_finder):
            return ""
        from ..execution.dataset_discovery import format_candidates
        names = await self._suggest_dataset_names(context, plan)
        context.execution_results["dataset_search_names"] = names
        try:
            candidates = await self._dataset_finder(plan, context.research_topic or "", context.hypothesis or "",
                                                    names=names)
        except Exception as exc:  # noqa: BLE001 - discovery is optional; the engineer still has the generic guidance
            logger.warning("dataset discovery failed: %s", exc)
            return ""
        self._candidates = list(candidates)
        self._report("datasets_found", count=len(self._candidates), names=list(names or []))
        context.execution_results["dataset_candidates"] = [
            {"name": c.name, "source": c.source, "url": c.url, "rows": c.rows, "columns": len(c.columns),
             "matched": c.matched}
            for c in candidates]
        return format_candidates(candidates)

    SUGGEST_PROMPT = ("You name public benchmark datasets. Give the short, exact names under which well-known public "
                      "datasets of EXACTLY the research topic's task are published (as on OpenML, Hugging Face, "
                      "MoleculeNet, UCI, Kaggle), most suitable first, e.g. \"ESOL\", \"FreeSolv\" for solubility. The "
                      "data must carry the labels of that task (fraud / not fraud for fraud detection, not credit risk "
                      "or loan default). Names only: no URLs, no descriptions. Reply with ONLY "
                      "{\"datasets\": [\"name\", ...]} (at most 5).")

    async def _suggest_dataset_names(self, context: AgentContext, plan: dict) -> list[str]:
        planned = [d.get("name") if isinstance(d, dict) else str(d) for d in (plan.get("datasets") or [])][:3]
        return await suggest_dataset_names(self._llm, self._model_config, context.research_topic or "",
                                           context.hypothesis or "", planned)

    def _store_result(self, results: dict, result) -> None:
        ok = result.status.name == "SUCCESS"
        results["status"] = ("success" if self._bug_count == 0 else "completed_after_debug") if ok else "failed"
        results["debug_iterations"] = self._bug_count
        results["stdout"] = result.stdout[-5000:]
        results["network"] = self.network
        sources = self._data_sources(result.stdout)
        if sources:
            results["data_sources"] = sources
        if not ok:
            results["stderr"] = (result.stderr or result.error_traceback or "")[-5000:]
        metrics, runs, stats = self._final_metrics(result.stdout) if ok else ({}, [], {})
        if runs:
            results["per_seed"] = runs
            results["metric_stats"] = stats
        if metrics:
            results["metrics"] = metrics

    def _final_metrics(self, stdout: str) -> tuple[dict, list, dict]:
        """(metrics, per-seed runs, stats). With repetitions over seeds the metrics are the means computed here plus
        RESULTS_JSON, without loose printed lines: those are per-seed values ("Proposed MAE: 0.4956" of the last seed)
        that _extract_metrics would add as extra metrics. Without seeds, _extract_metrics."""
        runs = parse_seed_results(stdout)
        if not runs:
            return self._extract_metrics(stdout), [], {}
        stats = summarize(runs)
        return {**self._results_json(stdout), **{name: s["mean"] for name, s in stats.items()}}, runs, stats

    def _data_sources(self, stdout: str) -> list[str]:
        """The script's ``DATA_SOURCE:`` lines; without any, the verified dataset whose columns the script printed."""
        sources = [line.split(":", 1)[1].strip() for line in (stdout or "").splitlines()
                   if line.strip().startswith("DATA_SOURCE:") and line.split(":", 1)[1].strip()]
        if sources:
            return list(dict.fromkeys(sources))[:5]
        match = self._printed_candidate(stdout)
        return [f"{match.name} {match.url} (identified from the printed column names; the script printed no "
                f"DATA_SOURCE line)"] if match else []

    def _printed_candidate(self, stdout: str):
        """The verified candidate whose column names the script printed: the exact ``list(df.columns)`` repr, or (with
        at least 3 columns) every column name quoted in the output. The candidate with most columns wins."""
        stdout = stdout or ""
        best = None
        for c in self._candidates:
            cols = [str(x) for x in c.columns]
            if not cols:
                continue
            exact = repr(cols) in stdout
            quoted = len(cols) >= 3 and all(f"'{x}'" in stdout or f'"{x}"' in stdout for x in cols)
            if (exact or quoted) and (best is None or len(cols) > len(best.columns)):
                best = c
        return best

    def _problem(self, result, code: str = "") -> str | None:
        """What still has to be fixed: an error, or (with internet) a download that failed so the script fell back
        to synthetic data. None when the run is good."""
        if result.status.name != "SUCCESS":
            return result.stderr or result.error_traceback or f"Execution status: {result.status.name}"
        sources = " ".join(self._data_sources(result.stdout))
        if self.network and not self._asked_for_real_data and (not sources or "synthetic" in sources.lower()):
            self._asked_for_real_data = True  # once: some topics have no public dataset, then synthetic data is fine
            loaded = self._printed_candidate(result.stdout)
            if loaded is not None:
                return self._failed_after_load(loaded, result.stdout)
            if _DOWNLOAD_ERROR.search(result.stdout or ""):
                return ("The script ran, but downloading the real data failed (see the script output), so it used "
                        "synthetic data. Internet access IS available: use a different, real public source.")
            if self._datasets_block:
                return ("The script ran on synthetic data, but verified real datasets are available (listed below). Load "
                        "the one that fits the hypothesis with its exact loading code and use its real column names.")
            return ("The script ran on synthetic data, but internet access IS available. Use a real public dataset: the "
                    "one in the plan or the closest public equivalent for this hypothesis (keep the synthetic fallback "
                    "only for a failed download).")
        return (self._identical_problem(result) or self._implausible_problem(result) or self._seeds_problem(result)
                or self._averaging_problem(code, result) or self._constant_method_problem(result))

    def _averaging_problem(self, code: str, result=None) -> str | None:
        """Once: F1/precision/recall averaged with 'weighted' or 'micro' (see ``majority_averages``), or accuracy as
        the only metric."""
        if self._asked_for_class_metrics:
            return None
        if result is not None and accuracy_only(self._final_metrics(result.stdout)[0]):
            self._asked_for_class_metrics = True
            return ("The script ran, but it reports only accuracy. On imbalanced data (fraud, attacks, anomalies, rare "
                    "diseases) a model that always predicts the majority class gets an accuracy close to 1. Also "
                    "report the F1 of the positive/minority class (average='binary', label 1 = the positive class; "
                    "average='macro' for several classes) and, if the model gives scores, ROC-AUC, for every method "
                    "and in SEED_RESULTS and RESULTS_JSON, named like the accuracy metrics "
                    "(test_f1_proposed, test_f1_baseline_...).")
        found = majority_averages(code)
        if not found:
            return None
        self._asked_for_class_metrics = True
        return (f"The script ran, but it averages classification metrics with {', '.join(found)}. On imbalanced data "
                "these mostly measure the majority class: a model that never predicts the positive class still gets "
                "a weighted F1 close to 1. For a binary target use the default average='binary' with label 1 = the "
                "positive/minority class (fraud, attack, ...); for several classes use average='macro'. Keep the "
                "metric names, SEED_RESULTS and RESULTS_JSON.")

    def _constant_method_problem(self, result) -> str | None:
        """Once: a method got exactly the same value in every seed while the others vary (see ``constant_methods``)."""
        names = constant_methods(parse_seed_results(result.stdout))
        if self._asked_for_seeded_methods or not names:
            return None
        self._asked_for_seeded_methods = True
        return (f"The script ran, but {', '.join(names)} got exactly the same value in every seed while the other "
                "results vary with the seed. Either that method ignores the seed (it uses random_state=0 or a split "
                "made outside the seed loop: pass random_state=seed and use the split of the current seed), or it "
                "predicts the same class for every sample (check np.unique(y_pred)): a method that always predicts "
                "the majority class is broken, fix it. Keep the metric names, SEED_RESULTS and RESULTS_JSON.")

    def _implausible_problem(self, result) -> str | None:
        """Once: metric values that point to a bug rather than a result (see ``implausible_metrics``)."""
        if getattr(self, "_asked_for_sane_metrics", False):
            return None
        issues = implausible_metrics(self._final_metrics(result.stdout)[0])
        if not issues:
            return None
        self._asked_for_sane_metrics = True
        return ("The script ran, but some metrics are implausible and probably come from a bug:\n"
                + "\n".join(f"- {i}" for i in issues)
                + "\nFix the cause (keep the metric names, SEED_RESULTS and RESULTS_JSON). If the values are right, keep "
                "the code and explain them in a comment.")

    @staticmethod
    def _failed_after_load(candidate, stdout: str) -> str:
        """The real data loaded (its columns were printed) but the code after loading raised inside the script's
        try/except, which fell back to synthetic data: usually a guessed column name (``KeyError: 'label'``)."""
        from ..execution.dataset_discovery import label_columns
        errors = [line.strip() for line in (stdout or "").splitlines()
                  if re.search(r"(?i)\b(?:error|exception|failed|could not|keyerror)\b", line)
                  and "DATA_SOURCE" not in line][:3]
        labels = label_columns([str(c) for c in candidate.columns])
        return ("The real dataset LOADED (the script printed the columns of " + candidate.name + "), but code AFTER "
                "loading raised an error inside the try/except, so the script fell back to synthetic data"
                + (": " + " | ".join(errors) if errors else "") + ". Fix that code: use only the real column names "
                "printed above" + (f" (the label is probably {', '.join(labels)})" if labels else "")
                + ". Put only the download itself in the try/except, never the preprocessing.")

    def _seeds_problem(self, result) -> str | None:
        """Once: the run printed fewer than MIN_SEEDS SEED_RESULTS lines, so no variance or significance test."""
        if self._asked_for_seeds:
            return None
        runs = parse_seed_results(result.stdout)
        if len(runs) >= MIN_SEEDS:
            if seeds_vary(runs):
                return None
            self._asked_for_seeds = True
            return (f"The script ran, but all {len(runs)} seeds gave exactly the same results on every metric: the "
                    "seed does not reach the data split or the models, so the repetitions are one run copied and have "
                    "no variance. Inside the seed loop pass the seed to the split (train_test_split(..., "
                    "random_state=seed) or a shuffled KFold with random_state=seed) and to every model "
                    "(random_state=seed), keep the SEED_RESULTS and RESULTS_JSON lines.")
        self._asked_for_seeds = True
        return ("The script ran, but it printed fewer than 3 `SEED_RESULTS: {...}` lines, so the results have no "
                "variance and no significance test is possible. Wrap the split/train/evaluate procedure in a loop over "
                "seeds 0-4 and print one `SEED_RESULTS: {\"seed\": s, <metric>: value, ...}` line (json.dumps) per seed, "
                "with the same metric names, then RESULTS_JSON with the means. Keep it fast (smaller models if needed).")

    MAX_DISTINCT_REQUESTS = 2
    _SAME_COMPUTATION_HINTS = (
        "Typical causes: the option that distinguishes the methods is never used, the same model object or the same "
        "predictions are reused for all of them, or the step that differs is skipped. Note that tree models (random "
        "forest, gradient boosting, LightGBM, decision trees) give EXACTLY the same predictions after rescaling, "
        "standardising or multiplying features by positive weights, or any other monotonic per-feature transform: "
        "such a change does not make a different method. The proposed method must change what the model learns from "
        "(new derived features, a selected subset, different inputs) or the model itself.")

    def _identical_problem(self, result) -> str | None:
        """At most MAX_DISTINCT_REQUESTS times: every method got exactly the same metrics, so the comparison is void (a
        real tie on every metric is very unlikely; usually the variant setting is ignored or the same predictions are
        reused). The second request says that the previous fix changed nothing."""
        from .data_analyst_agent import identical_variants, proposed_copies
        asked = int(self._asked_for_distinct_methods)
        if asked >= self.MAX_DISTINCT_REQUESTS:
            return None
        metrics = self._final_metrics(result.stdout)[0]
        kinds, copies = identical_variants(metrics), proposed_copies(metrics)
        if not kinds and not copies:
            return None
        self._asked_for_distinct_methods = asked + 1
        shown = ", ".join(f"{k} = {v:.6g}" for k, v in list(metrics.items())[:8])
        what = (f"every method got exactly the same result on every metric ({', '.join(kinds)})" if kinds else
                f"the proposed method got exactly the same results as {', '.join(copies)} on every metric")
        again = ("" if not asked else
                 "This was already pointed out and the previous change did NOT change a single result: whatever it "
                 "changed does not affect the predictions. Do not repeat it; change the computation itself. ")
        return (f"The script ran, but {what} ({shown}). The methods compared are effectively the same computation. "
                + again + self._SAME_COMPUTATION_HINTS + " Make each method really implement what the hypothesis "
                "compares, and report only metrics that fit the task (e.g. no accuracy for a continuous regression "
                "target).")

    async def _debug_and_fix(self, code: str, result, problem: str = "") -> str | None:
        """Ask for a corrected script given the problem; None if the model returns no code."""
        self._bug_count += 1
        error = problem or result.stderr or result.error_traceback or f"Execution status: {result.status.name}"
        if result.status.name == "TIMEOUT":
            error += "\n" + timeout_hint(result.stdout)
        hints = error_hints(error)
        if hints:
            error += "\nHow to fix this kind of error:\n" + "\n".join(f"- {h}" for h in hints)
        simplify = ""
        if self._bug_count >= self._max_debug_iterations and result.status.name != "SUCCESS":
            # last chance for a failing script: a simpler script that runs beats a failed one
            simplify = ("\nThis is the last attempt. SIMPLIFY: replace hand-written networks, layers and optimizers with "
                        "scikit-learn estimators and say so in a comment. Exact imports: "
                        "`from sklearn.neural_network import MLPRegressor, MLPClassifier` (proposed method), "
                        "`from sklearn.linear_model import LinearRegression, LogisticRegression` and "
                        "`from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier` (baselines).")
        limits = ("internet is available, but if a download keeps failing (HTTP 404, DNS, timeout) switch to another "
                  "public source or fall back to synthetic data" if self.network else "no network, no downloads")
        debug_prompt = f"""The experiment script has a problem that must be fixed.

```python
{code}
```

Problem (last part):
```
{error[-3000:]}
```

Script output before it stopped (last part):
```
{(result.stdout or "(no output)")[-1500:]}
```

Fix the root cause. Remember: {limits}, only numpy/pandas/scipy/scikit-learn (no pip), no figures.{simplify}
Return the COMPLETE corrected script in ONE fenced python code block."""
        if self._datasets_block:
            debug_prompt += "\n\n" + self._datasets_block
        if not self._llm:
            return None
        return extract_code(await self._ask(debug_prompt))

    @staticmethod
    def _extract_metrics(stdout: str) -> dict:
        """Final metrics printed by the script: the ``RESULTS_JSON: {...}`` line if present (last one wins), plus
        printed values it left out (see ``_add_printed``), else every ``name: number`` / ``name = number`` line (a
        later value overwrites an earlier one, e.g. per epoch)."""
        json_metrics = EngineerAgent._results_json(stdout)
        if not json_metrics:
            return EngineerAgent._printed_metrics(stdout)
        return EngineerAgent._add_printed(json_metrics, EngineerAgent._printed_metrics(stdout, with_precision=True))

    @staticmethod
    def _add_printed(json_metrics: dict, printed: dict) -> dict:
        """Scripts sometimes print a method's result but leave it out of RESULTS_JSON (e.g. a baseline that beats the
        proposed method). Printed values of a metric kind that RESULTS_JSON reports are added, unless they repeat a
        value it already has (``Proposed MAE: 0.4870`` next to ``test_mae_proposed: 0.48700888``)."""
        from .data_analyst_agent import _metric_kind
        merged = dict(json_metrics)
        kinds: dict = {}
        for name, value in json_metrics.items():
            kinds.setdefault(_metric_kind(name), []).append(value)
        for name, (value, decimals) in printed.items():
            kind = _metric_kind(name)
            if kind is None or kind not in kinds or name in merged:
                continue
            tolerance = 0.5 * 10 ** -decimals + 1e-12
            if any(abs(value - v) <= tolerance for v in kinds[kind]):
                continue
            clean = re.sub(r"[\W_]+", "_", name).strip("_")  # "Baseline_(Random_Forest)_MAE" -> "Baseline_Random_Forest_MAE"
            merged.setdefault(clean, value)
            kinds[kind].append(value)
        return merged

    @staticmethod
    def _printed_metrics(stdout: str, with_precision: bool = False):
        """``name: number`` lines, the last value per name; with ``with_precision`` also the number of decimals."""
        found: dict[str, tuple[float, int]] = {}
        for name, value in _METRIC_LINE.findall(stdout or ""):
            try:
                number = float(value)
            except ValueError:
                continue
            decimals = len(value.split(".")[1].split("e")[0].split("E")[0]) if "." in value else 0
            found[name.strip().replace(" ", "_")] = (number, decimals)
        return found if with_precision else {k: v for k, (v, _) in found.items()}

    @staticmethod
    def _results_json(stdout: str) -> dict:
        """The flat numeric object of the last ``RESULTS_JSON:`` line ({} if none or unparsable)."""
        for line in reversed((stdout or "").splitlines()):
            if line.strip().startswith("RESULTS_JSON:"):
                payload = line.split(":", 1)[1].strip()
                try:
                    data = json.loads(payload)
                except ValueError:
                    try:  # print(dict) instead of json.dumps: single quotes, True/None, np.float64(0.5)
                        import ast
                        data = ast.literal_eval(re.sub(r"\b(?:np|numpy)\.\w+\(([^()]*)\)", r"\1", payload))
                    except (ValueError, SyntaxError):
                        break
                if isinstance(data, dict):
                    flat = {str(k): float(v) for k, v in data.items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool)}
                    if flat:
                        return flat
                break
        return {}


# Known errors of generated experiment scripts and the fix that works; the model alone tended to repeat the same
# error for every attempt (real runs: string labels, categorical columns, MNIST over the memory limit).
_ERROR_HINTS = [
    (re.compile(r"unexpected keyword argument 'base_estimator'"),
     "This scikit-learn version renamed base_estimator to estimator: BaggingClassifier(estimator=...), "
     "AdaBoostClassifier(estimator=...)."),
    (re.compile(r"inconsistent numbers of samples", re.IGNORECASE),
     "Labels and predictions come from different splits (e.g. y_test of size 200 against predictions or scores "
     "computed on X_train of size 600). Predict and score on the SAME split whose labels you pass: "
     "metric(y_test, model.predict(X_test)); recompute both inside the seed loop after the split of that seed."),
    (re.compile(r"Found unknown categor(?:y|ies)|'handle_unknown' parameter of OrdinalEncoder", re.IGNORECASE),
     "The test split holds categories the training split never saw. Exactly: "
     "`OrdinalEncoder(handle_unknown='use_encoded_value', unknown_value=-1)` (OrdinalEncoder does NOT accept "
     "handle_unknown='ignore') or `OneHotEncoder(handle_unknown='ignore')`; use the same encoder for every method."),
    (re.compile(r"pos_label=.* is not a valid label|Mix of label input types|Unknown label type", re.IGNORECASE),
     "The target holds strings (e.g. 'bad'/'good'): encode it to integers before training, e.g. "
     "`y = LabelEncoder().fit_transform(df[target])` (for a binary task 1 = the positive/minority class)."),
    (re.compile(r"could not convert string to float|Cannot use (?:mean|median) strategy with non-numeric|"
                r"dtype='?numeric'? is not compatible|non-numeric", re.IGNORECASE),
     "Some feature columns hold strings: split them by dtype. Numeric: `X.select_dtypes(include='number')` "
     "(SimpleImputer(strategy='median')); text/categorical: OrdinalEncoder(handle_unknown='use_encoded_value', "
     "unknown_value=-1) after filling missing values with 'missing', or drop them. Do it in a ColumnTransformer."),
    (re.compile(r"Shape of passed values is .*indices imply", re.IGNORECASE),
     "A transformer dropped columns (e.g. SimpleImputer drops all-missing columns), so the old column names no "
     "longer fit: do not rebuild a DataFrame with the original columns; keep the numpy array or drop all-empty "
     "columns first (`X = X.dropna(axis=1, how='all')`)."),
    (re.compile(r"exceeded its \d+ MB memory limit|MemoryError|Unable to allocate", re.IGNORECASE),
     "Out of memory: subsample the data right after loading (e.g. `df = df.sample(n=min(len(df), 10000), "
     "random_state=0)`), use float32, fewer features and smaller models; free large objects you no longer need."),
    (re.compile(r"least populated class in y has only \d+ member|populated classes in y have only \d+ member|"
                r"minimum number of groups for any class", re.IGNORECASE),
     "Some classes are too rare for a stratified split: make the task binary when the hypothesis allows it (e.g. "
     "normal vs. attack), or merge classes with fewer than 10 rows into 'other' / drop them, before splitting."),
    (re.compile(r"Input (?:X |y )?contains NaN|Input contains NaN|estimators that handle NaN", re.IGNORECASE),
     "The data has missing values (OpenML marks them '?', read as NaN). Impute INSIDE the model pipeline so every "
     "column is covered, including the ones created by encoding: numeric columns SimpleImputer(strategy='median'), "
     "string columns SimpleImputer(strategy='most_frequent') before the encoder, in a ColumnTransformer; drop rows "
     "whose TARGET is missing (`df = df.dropna(subset=[target])`). Do not impute only some columns."),
    (re.compile(r"Found array with 0 sample\(s\)|Not enough .{0,40}samples", re.IGNORECASE),
     "A filter on the data kept no rows, usually a comparison with a label value that does not occur exactly: print "
     "`df[target].value_counts()` and compare with the printed values (KDDCup99 writes 'normal.' with a trailing dot; "
     "labels may differ in case or spaces: compare `df[target].astype(str).str.strip().str.rstrip('.').str.lower()`). "
     "Never skip a method of the hypothesis because its data is empty."),
    (re.compile(r"ModuleNotFoundError: No module named", re.IGNORECASE),
     "That package is not installed and cannot be installed: use numpy/pandas/scipy/scikit-learn instead."),
]


def parse_run_metrics(stdout: str) -> tuple[dict, list, dict]:
    """``(metrics, per-seed runs, stats)`` of a finished script run, exactly as the engineer records them."""
    return EngineerAgent()._final_metrics(stdout)


_MAJORITY_AVERAGE = re.compile(r"\b(?:(?:f1|precision|recall|fbeta)_score|precision_recall_fscore_support)\s*\([^()]*(?:\([^()]*\)[^()]*)*"
                               r"average\s*=\s*['\"](weighted|micro)['\"]")


def majority_averages(code: str) -> list[str]:
    """The averages ``'weighted'`` / ``'micro'`` that the script passes to f1/precision/recall: on imbalanced data they
    are dominated by the majority class (fraud run: a baseline that always predicted "no fraud" got weighted F1
    0.997)."""
    return sorted({f"average='{m}'" for m in _MAJORITY_AVERAGE.findall(code or "")})


def accuracy_only(metrics: dict) -> bool:
    """The run's only comparable metric kind is accuracy (fraud run of 2026-12-15: accuracy 0.9988 with 0.17 %
    fraud, which a model that never predicts fraud also reaches)."""
    from .data_analyst_agent import _metric_groups
    groups = _metric_groups(metrics)
    kinds = {kind for kind, _ in groups}
    return kinds in ({"accuracy"}, {"acc"}) and all(len(v) >= 2 for v in groups.values())  # methods compared


def constant_methods(runs: list[dict]) -> list[str]:
    """Metrics with exactly the same value in every seed while other metrics vary: that method ignores the seed or
    predicts a constant. [] when nothing varies (then the seeds check applies) or with fewer than MIN_SEEDS runs."""
    from .statistics import MIN_SEEDS, constant, seeds_vary
    if len(runs) < MIN_SEEDS or not seeds_vary(runs):
        return []
    names = list(dict.fromkeys(k for r in runs for k in r))
    return [n for n in names if sum(n in r for r in runs) >= MIN_SEEDS and constant([r[n] for r in runs if n in r])]


def implausible_metrics(metrics: dict) -> list[str]:
    """Values that usually mean a bug: a ROC-AUC far below 0.5 (the score has the wrong sign: scikit-learn's anomaly
    detectors give HIGHER scores to NORMAL points) and a perfect AUC/accuracy/F1 of exactly 1.0 (the label, or a
    column derived from it, is among the features). Real run: AUC 0.29 and 0.05 for two detectors, 1.0 for a third."""
    issues = []
    for name, value in metrics.items():
        low = name.lower()
        if not isinstance(value, (int, float)):
            continue
        if "auc" in low and value < 0.4:
            issues.append(f"{name} = {value:.4g}: a ROC-AUC below 0.5 means the scores rank the classes the wrong way "
                          "round. For OneClassSVM / IsolationForest / LocalOutlierFactor use the NEGATED "
                          "decision_function / score_samples as the anomaly score, with label 1 = anomaly/attack.")
        elif re.search(r"auc|accuracy|(?:^|_)f1(?:_|$)", low) and value == 1.0:
            issues.append(f"{name} = 1.0 exactly: check that the target and every column derived from it (e.g. "
                          "'attack_type' next to 'target', 'label', 'class') are dropped from the features.")
    return issues


async def suggest_dataset_names(llm, model_config, topic: str, hypothesis: str = "", planned=()) -> list[str]:
    """Names of well-known public datasets for the topic (and hypothesis, if any). Models know benchmark names well
    even when they invent URLs; the names are only search terms, every hit is verified. [] without a model or on
    failure. Used by the engineer and, before any hypothesis exists, by the ideation agent."""
    if not llm:
        return []
    from dataclasses import replace
    from ..models.base import ChatMessage, ModelConfig
    from .parsing import chat_json
    user = f"Research topic: {topic}"
    if hypothesis:
        user += f"\nHypothesis: {hypothesis}"
    if planned:
        user += f"\nDatasets mentioned in the plan: {json.dumps(list(planned))}"
    config = replace(model_config, temperature=min(model_config.temperature, 0.2)) if model_config \
        else ModelConfig(model_name=DEFAULT_MODEL, temperature=0.2)
    msgs = [ChatMessage(role="system", content=EngineerAgent.SUGGEST_PROMPT), ChatMessage(role="user", content=user)]
    try:
        _, data = await chat_json(llm, msgs, config, required=("datasets",))
    except Exception as exc:  # noqa: BLE001
        logger.warning("dataset name suggestion failed: %s", exc)
        return []
    names = (data or {}).get("datasets")
    if not isinstance(names, list):
        return []
    return [n.strip() for n in names if isinstance(n, str) and 1 < len(n.strip()) <= 60 and "://" not in n][:5]


def timeout_hint(stdout: str) -> str:
    """Where a script that hit the time limit spent its time, from what it printed before it was stopped. A real run
    timed out four times downloading a 150 MB CSV while each fix only shrank the models: nothing had been printed."""
    lines = [line.strip() for line in (stdout or "").splitlines() if line.strip()]
    loaded = any(_SHAPE.search(line) or "columns" in line.lower() for line in lines)
    last = f" The last line it printed: {lines[-1][:200]!r}." if lines else ""
    if not loaded:
        downloading = bool(lines) and lines[-1].startswith("downloading ")
        return ("The script exceeded the time limit BEFORE the data had loaded (it printed "
                + ("nothing" if not lines else "no shape or columns") + " before it was stopped)." + last
                + (" The download was still running: fetch() kept what arrived and resumes it in the next run. Keep"
                   " the same dataset and the same fetch() call (do not switch to another source)."
                   if downloading else
                   " Downloads are slow here (about 0.3 MB/s): download every file with fetch(url) from the helpers,"
                   " which resumes an interrupted download in the next run, instead of pd.read_csv(url), which starts"
                   " from zero every time.")
                + " Print 'loading data...' before and the shape right after loading.")
    return ("The script exceeded the time limit AFTER the data loaded, while training/evaluating." + last
            + " Subsample the rows (e.g. 10000, random_state=0), use smaller models (fewer trees, fewer iterations,"
            " fewer CV folds) and keep the 5 seeds; print a line after each seed so the next run shows the progress.")


def error_hints(error: str) -> list[str]:
    """Concrete fixes for known error patterns in ``error`` (empty when none matches)."""
    return [hint for pattern, hint in _ERROR_HINTS if pattern.search(error or "")]


_DOWNLOAD_ERROR = re.compile(r"HTTP Error \d{3}|URLError|HTTPError|Name or service not known|name resolution|"
                             r"Connection (?:refused|reset)|timed out|OpenMLError|could not (?:download|fetch|load)",
                             re.IGNORECASE)
_SHAPE = re.compile(r"\(\d+,\s*\d+\)")  # a printed DataFrame shape, e.g. (14240, 31)
_METRIC_LINE = re.compile(r"^\s*([A-Za-z][\w \-./()]{0,60}?)\s*[:=]\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*$", re.MULTILINE)


def _attempt_record(n: int, code: str, result) -> dict:
    """One run of the experiment script as the dashboard shows it: the code, how it ended and its output (tails).
    ``problem`` (what the next fix was asked to solve) and ``used`` (the run the results come from) are added later."""
    return {"attempt": n, "code": code, "status": result.status.name.lower(),
            "seconds": round(float(getattr(result, "execution_time_seconds", 0) or 0), 1),
            "stdout": (result.stdout or "")[-2000:],
            "stderr": (result.stderr or result.error_traceback or "")[-2000:]}
