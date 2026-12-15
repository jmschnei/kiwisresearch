"""Data Analyst Agent.

Processes numerical results, generates high-quality visualizations, and extracts statistical conclusions.
"""

from __future__ import annotations

import json
import re
from .base import AgentContext, AgentOutput, AgentState, BaseAgent
from ..models.defaults import DEFAULT_MODEL
from .parsing import chat_json


def has_results(results: dict) -> bool:
    """True when the experiment ran to completion and printed something to analyse."""
    return results.get("status") in ("success", "completed_after_debug") and bool(results.get("metrics") or (results.get("stdout") or "").strip())


_LOWER_IS_BETTER = ("rmse", "mse", "mae", "loss", "error", "err", "mape", "nll", "perplexity")
_HIGHER_IS_BETTER = ("accuracy", "acc", "f1", "auc", "roc", "r2", "precision", "recall", "bleu", "rouge", "spearman",
                     "pearson", "score")


def _metric_kind(name: str) -> tuple[str, bool] | None:
    """(metric kind, lower_is_better) from a metric name such as ``test_mae_proposed`` or ``Random_Forest_RMSE``."""
    tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]
    for kind in _LOWER_IS_BETTER:
        if kind in tokens:
            return kind, True
    for kind in _HIGHER_IS_BETTER:
        if kind in tokens:
            return kind, False
    return None


def _metric_groups(metrics: dict) -> dict[tuple[str, bool], dict[str, float]]:
    """Metrics grouped by kind: {("mae", True): {"test_mae_proposed": 0.4, "test_mae_baseline": 0.5}, ...}."""
    groups: dict[tuple[str, bool], dict[str, float]] = {}
    for name, value in (metrics or {}).items():
        kind = _metric_kind(name)
        if kind and isinstance(value, (int, float)) and not isinstance(value, bool):
            groups.setdefault(kind, {})[name] = float(value)
    return groups


def identical_variants(metrics: dict) -> list[str]:
    """The metric kinds compared, when EVERY compared kind gives all methods exactly the same value (e.g. proposed,
    baseline and ablation all MAE 0.6087): the methods were not really different. [] otherwise."""
    import math
    compared = {kind: values for kind, values in _metric_groups(metrics).items() if len(values) >= 2}
    if not compared:
        return []
    for values in compared.values():
        first = next(iter(values.values()))
        if not all(math.isclose(v, first, rel_tol=1e-9, abs_tol=1e-12) for v in values.values()):
            return []
    return [kind.upper() for kind, _ in compared]


def proposed_copies(metrics: dict) -> list[str]:
    """Methods whose results equal the proposed method's on every metric kind both report (e.g. "proposed" and
    "baseline_lr" both RMSE 0.7116 and accuracy 0.4936): the proposed method is really that baseline."""
    import math
    by_method: dict[frozenset, dict] = {}
    for (kind, _), values in _metric_groups(metrics).items():
        for name, value in values.items():
            by_method.setdefault(frozenset(_method_label(name, kind)), {})[kind] = value
    proposed = [m for m in by_method if m & _PROPOSED]
    if len(proposed) != 1:
        return []
    mine = by_method[proposed[0]]
    copies = []
    for method, values in by_method.items():
        shared = set(values) & set(mine)
        if method != proposed[0] and shared and all(
                math.isclose(values[k], mine[k], rel_tol=1e-9, abs_tol=1e-12) for k in shared):
            copies.append("_".join(sorted(method)) or "unnamed")
    return copies


_PROPOSED = {"proposed", "ours", "our"}
_NOT_A_BASELINE = {"ablation", "ablated", "variant"}


_SPLITS = {"test", "val", "valid", "validation", "train", "training", "dev", "final", "mean", "avg", "score", "set"}
_HYP_STOP = {"with", "without", "than", "that", "those", "using", "based", "model", "models", "method", "methods",
             "network", "networks", "neural", "graph", "learning", "prediction", "predicting", "performance"}


def _method_label(name: str, kind: str) -> set[str]:
    """The tokens of a metric name that name the method: ``test_mse_attention`` -> {"attention"}."""
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t and t != kind and t not in _SPLITS}


def _proposed_by_hypothesis(names: list[str], kind: str, hypothesis: str) -> set[str]:
    """Metric names whose method label appears in the hypothesis, if exactly one method does (``attention`` in
    "GNNs with attention outperform ..."; ``rf`` does not). Empty when none or several methods match."""
    words = {w[:5] for w in re.findall(r"[a-z][a-z0-9\-]{2,}", (hypothesis or "").lower()) if w not in _HYP_STOP}
    matching = {}
    for n in names:
        label = _method_label(n, kind)
        if label and any(t[:5] in words for t in label if len(t) >= 3):
            matching.setdefault(frozenset(label), set()).add(n)
    return next(iter(matching.values())) if len(matching) == 1 else set()


def hypothesis_outcome(metrics: dict, hypothesis: str = "", runs: list | None = None) -> dict | None:
    """Whether the proposed method beat the baseline(s), from metric names such as ``test_mae_proposed`` /
    ``test_mae_baseline``: {"verdict", "detail", "significance_tested"}. Verdicts: "supported", "not_significant"
    (better, but not significantly over the seeds), "not_supported", "mixed", "inconclusive".

    Per metric kind the best proposed value is compared with the best baseline value (means when the metrics are
    means over seeds). With ``runs`` (one dict per seed, see ``statistics.parse_seed_results``) and at least
    ``MIN_SEEDS`` paired values, a difference counts only if a two-sided paired t-test gives p < 0.05. Without a
    ``proposed`` name, the method named in the ``hypothesis`` is taken as the proposed one when exactly one method
    matches. None when it cannot be told which value is the proposed method's."""
    import math
    from .statistics import ALPHA, MIN_SEEDS, constant, paired_test, paired_values
    per_kind, tested, comparisons = [], False, []
    for (kind, lower), values in _metric_groups(metrics).items():
        roles = _group_roles(values, kind, hypothesis)
        proposed = {n: v for n, v in values.items() if roles[n] == "proposed"}
        baselines = {n: v for n, v in values.items() if roles[n] == "baseline"}
        if not proposed or not baselines:
            continue
        pick = min if lower else max
        p_name = pick(proposed, key=proposed.get)
        b_name = pick(baselines, key=baselines.get)
        p, b = proposed[p_name], baselines[b_name]
        if math.isclose(p, b, rel_tol=1e-9, abs_tol=1e-12):
            outcome = "tie"
        else:
            outcome = "better" if (p < b) == lower else "worse"
        detail = f"{kind.upper()} proposed {p:.4g} vs. best baseline {b:.4g}, {'lower' if lower else 'higher'} is better"
        a_vals, b_vals = paired_values(runs or [], p_name, b_name)
        test = paired_test(a_vals, b_vals) if len(a_vals) >= MIN_SEEDS else None
        if test is not None and constant(a_vals) and constant(b_vals):
            # the seed changed nothing: one run repeated, no variance to test against
            detail += f"; the {len(a_vals)} seeds gave identical results, so no significance test was possible"
            test = None
        elif test is not None and all(math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12) for x, y in zip(a_vals, b_vals)):
            # the seeds vary, but both methods got the same value in every seed: a t-test (p = 1) says nothing here
            detail += (f"; both methods got the same value in each of the {len(a_vals)} seeds (the seeds themselves "
                       "vary), so no test can tell them apart")
            test = None
        wins = None
        if test is not None:
            tested = True
            wins = sum(1 for x, y in zip(a_vals, b_vals) if (x < y if lower else x > y))
            detail += (f"; mean over {test['n']} seeds, paired t-test p = {test['p']:.3g}, "
                       f"proposed better in {wins}/{test['n']} seeds")
            if outcome != "tie" and test["p"] >= ALPHA:
                outcome += "_ns"
        per_kind.append((outcome, detail))
        comparisons.append({"kind": kind.upper(), "lowerIsBetter": lower, "proposed": p_name, "proposedValue": p,
                            "baseline": b_name, "baselineValue": b, "outcome": outcome,
                            "p": test["p"] if test else None, "n": test["n"] if test else len(a_vals) or 1,
                            "wins": wins})
    if not per_kind:
        return None
    outcomes = {o for o, _ in per_kind}
    if outcomes == {"better"}:
        verdict = "supported"
    elif outcomes == {"tie"}:
        verdict = "inconclusive"
    elif outcomes <= {"better", "better_ns", "tie"} and "better_ns" in outcomes:
        verdict = "not_significant"
    elif outcomes <= {"worse", "worse_ns", "tie"}:
        verdict = "not_supported"
    else:
        verdict = "mixed"
    return {"verdict": verdict, "detail": "; ".join(d for _, d in per_kind), "significance_tested": tested,
            "comparisons": comparisons}


def _group_roles(values: dict, kind: str, hypothesis: str) -> dict[str, str]:
    """Role of each metric of one kind: "proposed", "baseline" or "ablation" (ablations/variants are not baselines).
    Without a ``proposed`` name, the method named in the hypothesis is the proposed one (see _proposed_by_hypothesis)."""
    tokens = {n: set(re.split(r"[^a-z0-9]+", n.lower())) for n in values}
    if not any(tokens[n] & _PROPOSED for n in values):
        for n in _proposed_by_hypothesis(list(values), kind, hypothesis):
            tokens[n] = tokens[n] | {"proposed"}
    return {n: "proposed" if tokens[n] & _PROPOSED else "ablation" if tokens[n] & _NOT_A_BASELINE else "baseline"
            for n in values}


def metric_roles(metrics: dict, hypothesis: str = "") -> dict[str, dict]:
    """Per metric name: {"kind", "lowerIsBetter", "role", "best"}; "best" marks the best value of its kind (ties all
    marked) when the kind compares two or more methods. Metrics of no known kind are left out."""
    import math
    out: dict[str, dict] = {}
    for (kind, lower), values in _metric_groups(metrics).items():
        roles = _group_roles(values, kind, hypothesis)
        best = (min if lower else max)(values.values())
        for name, value in values.items():
            out[name] = {"kind": kind.upper(), "lowerIsBetter": lower, "role": roles[name],
                         "best": len(values) > 1 and math.isclose(value, best, rel_tol=1e-9, abs_tol=1e-12)}
    return out


def hypothesis_verdict_note(metrics: dict, hypothesis: str = "", runs: list | None = None) -> str:
    """Mandatory statement about the hypothesis for the writer and the reviewer (empty when it cannot be computed)."""
    outcome = hypothesis_outcome(metrics, hypothesis, runs)
    if not outcome:
        return ""
    text = {
        "supported": "The results SUPPORT the hypothesis on every compared metric"
                     + (" (statistically significant over the seeds)." if outcome["significance_tested"]
                        else " (single run: no significance test was possible)."),
        "not_significant": "The proposed method is better on average, but NOT significantly (paired t-test over the "
                           "seeds, p >= 0.05): the results do not establish the hypothesis.",
        "not_supported": "The results do NOT support the hypothesis: the proposed method is not better than the baseline.",
        "mixed": "The results support the hypothesis only PARTIALLY: better on some metrics, not on others.",
        "inconclusive": "The results are INCONCLUSIVE: the proposed method and the baseline performed the same.",
    }[outcome["verdict"]]
    rule = "" if outcome["verdict"] == "supported" else (
        " Never write that the results show, confirm or demonstrate the hypothesis: present it as the hypothesis that "
        "was tested, then state this verdict (in the abstract too).")
    return f"HYPOTHESIS VERDICT (computed from the metrics; mandatory): {text} ({outcome['detail']}).{rule}"


def statistics_note(results: dict) -> str:
    """Mean ± std over the seeds for every metric, computed from the SEED_RESULTS lines (empty for a single run)."""
    stats = results.get("metric_stats") or {}
    if not stats:
        return ("Single run (no repetitions): there is no variance and no significance test; say so and do not claim "
                "statistical significance.") if has_results(results) else ""
    n = max(s["n"] for s in stats.values())
    if n > 1 and all(s["std"] <= 1e-9 * max(1.0, abs(s["mean"])) for s in stats.values()):
        return (f"The {n} seeds gave IDENTICAL results on every metric (std 0): the seed did not change the data split "
                "or the models, so this is effectively a single run, with no variance and no significance test. Say so "
                "and do not claim statistical significance.")
    lines = [f"- {name}: {s['mean']:.4g} ± {s['std']:.2g} (n = {s['n']})" for name, s in stats.items()]
    text = (f"Statistics over {n} seeds (computed from the per-seed results; authoritative; mean ± sample std):\n"
            + "\n".join(lines))
    if same_in_every_seed(results.get("per_seed") or []):
        text += ("\nThe results DO vary across the seeds (std above). What is zero is the DIFFERENCE between the "
                 "methods: they got the same value in every seed. Never write that there is no variance or no "
                 "variability; write that the methods could not be told apart.")
    return text


def same_in_every_seed(runs: list[dict]) -> bool:
    """True when, in every seed, all methods got exactly the same value on every compared metric (per-seed version
    of ``identical_variants``), while the seeds themselves differ."""
    from .statistics import MIN_SEEDS, seeds_vary
    if len(runs) < MIN_SEEDS or not seeds_vary(runs):
        return False
    return all(identical_variants({k: v for k, v in r.items() if k != "seed"}) for r in runs)


_NO_VARIANCE = re.compile(r"\b(?:no|zero|without|lack of|absence of)\s+(?:\w+\s+)?(?:variance|variability|variation)\b"
                          r"|\bvariance\s+(?:is|was|of)\s+(?:zero|0)\b", re.I)


def fix_variance_claims(items: list, results: dict) -> tuple[list, list[dict]]:
    """Rewrite analyst statements that claim there is no variance when the per-seed results do vary (the analyst
    confuses "the methods tie in every seed" with "no variance"). Returns (items, [{"original", "corrected"}])."""
    stats = results.get("metric_stats") or {}
    from .statistics import seeds_vary
    if not stats or not seeds_vary(results.get("per_seed") or []):
        return items, []
    n = max(s["n"] for s in stats.values())
    stds = sorted(s["std"] for s in stats.values())
    spread = f"std {stds[0]:.2g}" if stds[0] == stds[-1] else f"std {stds[0]:.2g} to {stds[-1]:.2g}"
    if same_in_every_seed(results.get("per_seed") or []):
        fixed = (f"The results vary across the {n} seeds ({spread}), but the methods got the same value in every "
                 "seed, so the experiment cannot tell them apart and no significance test is meaningful.")
    else:
        fixed = f"The results vary across the {n} seeds ({spread})."
    out, corrections = [], []
    for item in items:
        if isinstance(item, str) and _NO_VARIANCE.search(item):
            corrections.append({"original": item, "corrected": fixed})
            if fixed not in out:
                out.append(fixed)
        else:
            out.append(item)
    return out, corrections


def metric_ranking(metrics: dict) -> str:
    """Per metric kind, the results ordered best-first, computed here so no model has to compare numbers."""
    groups = _metric_groups(metrics)
    lines = []
    for (kind, lower), values in groups.items():
        if len(values) < 2:
            continue
        ordered = sorted(values.items(), key=lambda kv: kv[1], reverse=not lower)
        best = [n for n, v in ordered if v == ordered[0][1]]
        parts = [f"{ordered[0][0]} = {ordered[0][1]:.4g}"]
        for (_, prev), (n, v) in zip(ordered, ordered[1:]):
            parts.append(("= " if v == prev else ("< " if lower else "> ")) + f"{n} = {v:.4g}")
        verdict = f"best: {best[0]}" if len(best) == 1 else "tie between " + ", ".join(best)
        lines.append(f"- {kind.upper()} ({'lower' if lower else 'higher'} is better), best first: "
                     + " ".join(parts) + f"  -> {verdict}")
    if not lines:
        return ""
    text = "Ranking computed from the metrics (authoritative; do not contradict it):\n" + "\n".join(lines)
    if identical_variants(metrics):
        text += ("\nAll methods produced exactly the same values: the experiment did not distinguish them, so it "
                 "neither supports nor refutes the hypothesis. Say so; do not claim any method is better.")
    return text


def data_source_note(results: dict) -> str:
    """The data the experiment really used, as the script reported it (``DATA_SOURCE:`` lines)."""
    from ..papers.dataset_check import dataset_facts
    sources = results.get("data_sources") or []
    if sources:
        name = dataset_facts(results).get("name")
        note = ("Data actually used: " + name + " (the verified dataset the script loaded)." if name else
                "Data actually used (reported by the experiment script): " + "; ".join(sources) + ".")
        if any("synthetic" in s.lower() for s in sources):
            note += " Synthetic data cannot show real-world performance: state this as a limitation."
        return note + " Describe the data exactly like this in the Experiments section; do not name other datasets."
    return ("The experiment did not report its data source: do not claim it used a specific real dataset; say the "
            "data source is unverified.")


class DataAnalystAgent(BaseAgent):
    ROLE = "data_analyst"
    DESCRIPTION = (
        "You are the Data Analyst agent. You process numerical results from experiments, generate "
        "high-quality publication-ready visualizations, perform statistical analysis, and extract "
        "actionable conclusions."
    )

    SYSTEM_PROMPT = """You are the Data Analyst agent for a scientific research system.

Your responsibilities:
1. Process experimental results (CSV, JSON, or raw numbers)
2. Generate statistical summaries (means, standard deviations, confidence intervals)
3. Perform significance testing (t-tests, ANOVA, etc.) when applicable
4. Create publication-quality visualizations (bar charts, line plots, heatmaps, boxplots)
5. Extract conclusions from the data

Visualization standards:
- Use matplotlib/seaborn/plotly for high-quality figures
- Include proper labels, titles, legends, and error bars
- Use colorblind-friendly palettes
- Export figures as both PNG (publication) and SVG (vector) when possible
- Save analysis code for reproducibility

Statistical reporting standards:
- Report means ± standard deviations
- Report p-values with significance markers (* p<0.05, ** p<0.01, *** p<0.001)
- Report effect sizes where applicable
- Note assumptions and limitations of statistical tests

Respond in structured format when providing analysis:
```json
{
  "statistical_summary": {
    "mean_values": {...},
    "std_deviations": {...},
    "confidence_intervals": {..."95% CI lower, upper"},
    "significance_tests": [...]
  },
  "visualizations": [
    {"type": "bar_chart|line_plot|heatmap|boxplot", "title": "...", "data_ref": "...", "filename": "..."}
  ],
  "conclusions": ["conclusion1", ...],
  "limitations": ["limitation1", ...],
  "recommendations": ["recommendation1", ...]
}
```"""

    def _no_results(self, context: AgentContext, results: dict) -> AgentOutput:
        """No experiment output: report that honestly instead of asking the model to analyse nothing."""
        status = results.get("status", "not run")
        errors = [l.strip() for l in (results.get("stderr") or "").splitlines() if l.strip()]
        reason = results.get("error") or (errors[-1][:300] if errors else "no output")  # the exception, not the traceback
        limitation = (f"The experiment did not produce results (status: {status}; {reason.strip()}). "
                      "No quantitative claim about the hypothesis can be made from this run.")
        context.analysis.update({
            "results_available": False, "statistical_summary": {}, "conclusions": [],
            "limitations": [limitation], "recommendations": ["Fix the experiment code and run it again."],
            "visualization_code": None, "analysis_raw": "",
        })
        self.state = AgentState.COMPLETED
        self.output = AgentOutput(agent_name=self.name, state=AgentState.COMPLETED,
                                  data={"results_available": False, "conclusions": [], "visualization_code_available": False})
        return self.output

    def __init__(self, llm_provider=None, model_config=None):
        super().__init__("data-analyst-agent")
        self._llm = llm_provider
        self._model_config = model_config

    async def execute(self, context: AgentContext) -> AgentOutput:
        self.state = AgentState.RUNNING
        
        results = context.execution_results
        if not has_results(results):
            return self._no_results(context, results)

        metrics = results.get("metrics") or {}
        stdout_tail = "\n".join((results.get("stdout") or "").splitlines()[-50:])  # final metrics are printed last
        data_summary = (f"Final metrics (parsed from the run):\n{json.dumps(metrics, indent=2)}\n\n" if metrics else "")
        ranking = "\n".join(filter(None, (metric_ranking(metrics), statistics_note(results),
                                          hypothesis_verdict_note(metrics, context.hypothesis, results.get("per_seed")))))
        if ranking:
            data_summary = ranking + "\n\n" + data_summary
        data_summary += f"Last lines of the experiment output:\n{stdout_tail}"

        prompt = f"""Analyze the experimental results below.

Hypothesis: {context.hypothesis}
{data_source_note(results)}

{data_summary[:4000]}

Rules: use ONLY the numbers above. Do not invent means, standard deviations, confidence intervals or p-values that
are not given above (the statistics block, if present, was computed from the per-seed results and may be quoted);
if a statistic is not available, say so in "limitations". Without repetitions over seeds there is no variance, so
do not claim statistical significance. State whether the results support the hypothesis: the proposed method only
"outperforms" a baseline if the ranking and the verdict above say so.
Optionally include Python visualization code that reads results.json."""

        if self._llm:
            from ..models.base import ChatMessage, ModelConfig
            config = self._model_config or ModelConfig(model_name=DEFAULT_MODEL, temperature=0.3)
            msgs = [
                ChatMessage(role="system", content=self.SYSTEM_PROMPT),
                ChatMessage(role="user", content=prompt),
            ]
            response_text, parsed = await chat_json(self._llm, msgs, config, required=("conclusions",))
            data = parsed or {}
        else:
            response_text, data = "# Data Analyst placeholder", {}

        # Visualization code comes from the first reply

        # Extract visualization code
        viz_code_match = re.search(r'```(?:python)?\s*\n(.*?)```', response_text, re.DOTALL)
        
        # comparisons whose own quoted numbers say the opposite are rewritten from those numbers
        from .comparison_check import check_conclusions
        conclusions = data.get("conclusions", [])
        conclusions, corrected = check_conclusions(conclusions if isinstance(conclusions, list) else [conclusions])
        limitations = data.get("limitations", [])
        limitations = limitations if isinstance(limitations, list) else [limitations]
        conclusions, fixed_c = fix_variance_claims(conclusions, results)
        limitations, fixed_l = fix_variance_claims(limitations, results)
        corrected = list(corrected) + fixed_c + fixed_l

        analysis_output = {
            "results_available": True,
            "analysis_raw": response_text,
            "statistical_summary": data.get("statistical_summary", {}),
            "conclusions": conclusions,
            "corrected_conclusions": corrected,
            "limitations": limitations,
            "recommendations": data.get("recommendations", []),
            "visualization_code": viz_code_match.group(1) if viz_code_match else None,
        }

        # Store in context
        context.analysis.update(analysis_output)

        self.state = AgentState.COMPLETED
        self.output = AgentOutput(
            agent_name=self.name,
            state=AgentState.COMPLETED,
            data={
                "conclusions": analysis_output["conclusions"],
                "visualization_code_available": analysis_output["visualization_code"] is not None,
            },
        )
        return self.output
