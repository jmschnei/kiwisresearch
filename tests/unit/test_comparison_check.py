"""Comparison claims in the analyst's conclusions are checked against the numbers they quote."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.agents.comparison_check import check_conclusions, check_sentence


def test_contradicted_claim_is_rewritten_from_its_numbers():
    fixed = check_sentence("The proposed method outperforms the Random Forest method in terms of MAE (0.8492 vs 0.8227) "
                           "and MSE (1.1872 vs 1.1352).")
    assert fixed == ("The proposed method is worse than the Random Forest method on MAE (0.8492 vs 0.8227, lower is "
                     "better); it is worse than the Random Forest method on MSE (1.1872 vs 1.1352, lower is better).")
    assert check_sentence("Model A is better than model B with an accuracy of 0.71 vs 0.80.").startswith(
        "Model A is worse than model B on ACCURACY (0.71 vs 0.8, higher is better)")


def test_consistent_or_uncheckable_claims_are_kept():
    assert check_sentence("The proposed method outperforms the baseline in terms of MAE (0.85 vs 0.93).") is None
    assert check_sentence("The proposed method outperforms the baseline.") is None  # no numbers: nothing to check
    assert check_sentence("The proposed method does not outperform the baseline (MAE 0.95 vs 0.90).") is None
    assert check_sentence("The proposed method underperforms the baseline on accuracy (0.70 vs 0.75).") is None
    assert check_sentence("The dataset has 1128 molecules, 10 vs 12 features.") is None  # no comparison verb


def test_negated_and_worse_claims_are_checked_too():
    assert check_sentence("The proposed method does not outperform the baseline on MAE (0.80 vs 0.90).").startswith(
        "The proposed method is better than the baseline on MAE")
    assert check_sentence("The proposed method is worse than the baseline on RMSE (0.5 vs 0.7).").startswith(
        "The proposed method is better than the baseline on RMSE")
    assert "performs the same as" in check_sentence("A outperforms B on MAE (0.5 vs 0.5).")


def test_check_conclusions_keeps_other_items():
    items = ["Intro sentence. A outperforms B on MAE (0.9 vs 0.8).", "A is fine.", {"text": "kept"}]
    out, fixes = check_conclusions(items)
    assert out[0] == "Intro sentence. A is worse than B on MAE (0.9 vs 0.8, lower is better)."
    assert out[1:] == items[1:] and len(fixes) == 1 and fixes[0]["original"].startswith("A outperforms")


def test_analyst_corrects_its_conclusions():
    from kiwis.agents.data_analyst_agent import DataAnalystAgent
    from kiwis.models.base import ChatMessage, ModelConfig
    from kiwis.orchestrator.pipeline import PipelineState

    class LLM:
        async def chat(self, messages, config):
            return ChatMessage("assistant", json.dumps({"conclusions": [
                "The proposed method outperforms RF in terms of MAE (0.8492 vs 0.8227)."]}))

    state = PipelineState(research_topic="t")
    state.execution_results = {"status": "success", "metrics": {"test_mae_proposed": 0.8492, "test_mae_rf": 0.8227}}
    asyncio.run(DataAnalystAgent(llm_provider=LLM(), model_config=ModelConfig(model_name="m")).execute(state))
    assert state.analysis["conclusions"] == ["The proposed method is worse than RF on MAE (0.8492 vs 0.8227, lower is better)."]
    assert state.analysis["corrected_conclusions"][0]["original"].startswith("The proposed method outperforms RF")
