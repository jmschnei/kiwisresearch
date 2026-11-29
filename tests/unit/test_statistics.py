"""Statistics over seeds: parsing, mean/std, paired t-test (checked against scipy values), verdict and paper table."""

import asyncio
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.agents.data_analyst_agent import hypothesis_outcome, hypothesis_verdict_note, statistics_note
from kiwis.agents.statistics import paired_test, parse_seed_results, summarize, t_two_sided_p


def test_t_distribution_matches_tables_and_scipy():
    # two-sided critical values from t tables
    for t, df, p in [(2.776, 4, 0.05), (12.706, 1, 0.05), (2.228, 10, 0.05), (4.604, 4, 0.01), (1.96, 10**6, 0.05)]:
        assert abs(t_two_sided_p(t, df) - p) < 5e-4
    # scipy.stats.ttest_rel on the same data (run in the sandbox image): t = -2.09245749, p = 0.10453999978
    r = paired_test([1, 2, 3, 4, 5], [1.1, 2.3, 2.9, 4.4, 5.2])
    assert abs(r["t"] + 2.092457497388747) < 1e-9 and abs(r["p"] - 0.10453999977837546) < 1e-9
    r = paired_test([0.66, 0.65, 0.67, 0.64, 0.66], [0.54, 0.55, 0.53, 0.56, 0.54])
    assert abs(r["p"] - 0.0003905843495180631) < 1e-12
    assert paired_test([0.5, 0.52, 0.49], [0.51, 0.50, 0.50])["p"] == 1.0  # scipy: t = 0, p = 1
    assert paired_test([1.0, 2.0], [0.0, 1.0])["p"] == 0.0 and paired_test([1.0], [0.0]) is None


def test_parse_and_summarize():
    out = ('SEED_RESULTS: {"seed": 0, "mae_proposed": 0.5, "mae_baseline": 0.6}\nnoise\n'
           "SEED_RESULTS: {'seed': 1, 'mae_proposed': np.float64(0.7), 'mae_baseline': 0.8, 'ok': True}\n"
           'SEED_RESULTS: {"seed": 1, "mae_proposed": 0.6, "mae_baseline": 0.7}\n'  # repeated seed replaces
           'SEED_RESULTS: not json\n')
    runs = parse_seed_results(out)
    assert runs == [{"mae_proposed": 0.5, "mae_baseline": 0.6}, {"mae_proposed": 0.6, "mae_baseline": 0.7}]
    stats = summarize(runs)
    assert math.isclose(stats["mae_proposed"]["mean"], 0.55) and stats["mae_proposed"]["n"] == 2
    assert math.isclose(stats["mae_proposed"]["std"], math.sqrt(0.005))


def _runs(proposed, baseline):
    return [{"test_mae_proposed": p, "test_mae_baseline": b} for p, b in zip(proposed, baseline)]


def _means(runs):
    return {k: s["mean"] for k, s in summarize(runs).items()}


def test_verdict_uses_the_paired_test():
    clear = _runs([0.50, 0.51, 0.49, 0.50, 0.52], [0.60, 0.61, 0.59, 0.62, 0.60])
    out = hypothesis_outcome(_means(clear), runs=clear)
    assert out["verdict"] == "supported" and out["significance_tested"]
    assert "5 seeds" in out["detail"] and "better in 5/5 seeds" in out["detail"]

    noisy = _runs([0.50, 0.70, 0.45, 0.66, 0.52], [0.60, 0.55, 0.62, 0.58, 0.61])  # better on average, by chance
    out = hypothesis_outcome(_means(noisy), runs=noisy)
    assert out["verdict"] == "not_significant" and "p = " in out["detail"]
    assert "NOT significantly" in hypothesis_verdict_note(_means(noisy), runs=noisy)

    worse_noisy = _runs([0.62, 0.55, 0.70, 0.58, 0.61], [0.60, 0.61, 0.59, 0.60, 0.60])
    assert hypothesis_outcome(_means(worse_noisy), runs=worse_noisy)["verdict"] == "not_supported"

    single = {"test_mae_proposed": 0.5, "test_mae_baseline": 0.6}  # no seeds: as before, flagged in the note
    assert hypothesis_outcome(single)["verdict"] == "supported" and not hypothesis_outcome(single)["significance_tested"]
    assert "single run" in hypothesis_verdict_note(single)


def test_statistics_note():
    runs = _runs([0.5, 0.6, 0.7], [0.6, 0.6, 0.6])
    note = statistics_note({"status": "success", "metric_stats": summarize(runs), "metrics": _means(runs)})
    assert "over 3 seeds" in note and "test_mae_proposed: 0.6 ± 0.1 (n = 3)" in note
    assert "Single run" in statistics_note({"status": "success", "metrics": {"mae": 0.5}})


def test_engineer_stores_seed_statistics_and_asks_for_seeds_once():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.models.base import ChatMessage, ModelConfig
    from kiwis.orchestrator.pipeline import PipelineState

    seeded = "".join(f'SEED_RESULTS: {json.dumps({"seed": i, "mae_proposed": 0.5 + i / 100, "mae_baseline": 0.6})}\n'
                     for i in range(3)) + 'RESULTS_JSON: {"mae_proposed": 0.99, "mae_baseline": 0.6}'

    class Box:
        network_enabled = False

        def __init__(self, outputs):
            self.outputs, self.runs = list(outputs), 0

        async def execute_python(self, code, filename="experiment.py"):
            self.runs += 1
            return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=self.outputs.pop(0))

    class Coder:
        def __init__(self):
            self.prompts = []

        async def chat(self, messages, config):
            self.prompts.append(messages[-1].content)
            return ChatMessage("assistant", "```python\nprint(1)\n```")

    llm, box, state = Coder(), Box(['RESULTS_JSON: {"mae_proposed": 0.5, "mae_baseline": 0.6}', seeded]), PipelineState()
    asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=box).execute(state))
    results = state.execution_results
    assert box.runs == 2 and "fewer than 3 `SEED_RESULTS" in llm.prompts[1]
    assert len(results["per_seed"]) == 3 and results["metric_stats"]["mae_proposed"]["n"] == 3
    assert math.isclose(results["metrics"]["mae_proposed"], 0.51)  # the computed mean wins over RESULTS_JSON
    assert "5 seeds" in EngineerAgent().system_prompt() and "SEED_RESULTS" in EngineerAgent().system_prompt()


def test_paper_table_shows_mean_and_std():
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.orchestrator.pipeline import PipelineState
    runs = _runs([0.5, 0.6, 0.7], [0.6, 0.6, 0.6])
    state = PipelineState()
    state.execution_results = {"status": "success", "metrics": _means(runs), "metric_stats": summarize(runs),
                               "per_seed": runs, "data_sources": ["ESOL"]}
    table = WriterAgent._results_tables(state)[0]
    assert "Mean $\\pm$ std (3 seeds)" in table["content"] and "0.6 $\\pm$ 0.1" in table["content"]
    assert "over 3 seeds" in table["caption"]
