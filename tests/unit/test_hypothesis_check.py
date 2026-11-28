"""The paper must not present the hypothesis as a finding the experiment did not support."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.agents.data_analyst_agent import hypothesis_outcome, hypothesis_verdict_note
from kiwis.papers.hypothesis_check import fix_hypothesis_claims, restates_hypothesis, _content

HYP = ("Graph neural networks that focus solely on global graph structure yield better molecular property "
       "prediction performance than those that also incorporate local structure information.")


def test_hypothesis_outcome():
    worse = hypothesis_outcome({"test_mae_baseline": 0.75, "test_mae_proposed": 1.64})
    assert worse["verdict"] == "not_supported" and "MAE proposed 1.64 vs. best baseline 0.75" in worse["detail"]
    assert hypothesis_outcome({"mae_proposed": 0.4, "mae_baseline": 0.5})["verdict"] == "supported"
    assert hypothesis_outcome({"acc_ours": 0.9, "acc_rf": 0.8, "acc_lr": 0.95})["verdict"] == "not_supported"  # best baseline
    assert hypothesis_outcome({"mae_proposed": 0.4, "mae_baseline": 0.5,
                               "f1_proposed": 0.6, "f1_baseline": 0.7})["verdict"] == "mixed"
    assert hypothesis_outcome({"mae_proposed": 0.5, "mae_baseline": 0.5})["verdict"] == "inconclusive"
    # an ablation is not a baseline; names that do not mark the proposed method give no verdict
    assert hypothesis_outcome({"mae_proposed": 0.5, "mae_ablation": 0.4, "mae_baseline": 0.6})["verdict"] == "supported"
    assert hypothesis_outcome({"mae_rf": 0.5, "mae_lr": 0.6}) is None
    assert "do NOT support" in hypothesis_verdict_note({"mae_proposed": 0.6, "mae_baseline": 0.5})
    assert "Never write" not in hypothesis_verdict_note({"mae_proposed": 0.4, "mae_baseline": 0.5})
    assert hypothesis_verdict_note({"mae": 0.4}) == ""


def test_restatement_detection():
    words = _content(HYP)
    assert restates_hypothesis("Our results show that GNNs that focus solely on global graph structure yield better "
                               "molecular property prediction performance than those that also incorporate local "
                               "structure information.", words)
    assert not restates_hypothesis("We hypothesize that graph neural networks focusing on global graph structure yield "
                                   "better molecular property prediction than local structure information.", words)
    assert not restates_hypothesis("Our results do not show that global graph structure yields better molecular "
                                   "property prediction than local structure information.", words)  # negated
    assert not restates_hypothesis("Our results show that the proposed method has a higher MAE.", words)  # unrelated


def test_fix_replaces_only_false_claims_and_keeps_layout():
    paper = {"abstract": "We study GNNs. Our results show that graph neural networks that focus solely on global graph "
                         "structure yield better molecular property prediction performance than those that also "
                         "incorporate local structure information. The proposed method does not outperform it.",
             "sections": {"conclusion": "First paragraph.\n\nWe found that global graph structure gives better molecular "
                                        "property prediction than local structure information in neural networks.",
                          "method": "We test whether graph structure helps."}}
    fixes = fix_hypothesis_claims(paper, HYP, "not_supported", "MAE proposed 1.6 vs. best baseline 0.7, lower is better")
    assert [f["section"] for f in fixes] == ["abstract", "conclusion"]
    assert paper["abstract"].startswith("We study GNNs. The experiment does not support the hypothesis that graph neural")
    assert paper["abstract"].endswith("The proposed method does not outperform it.")
    assert paper["sections"]["conclusion"].startswith("First paragraph.\n\nThe experiment does not support")
    assert paper["sections"]["method"] == "We test whether graph structure helps."
    assert fix_hypothesis_claims(paper, HYP, "not_supported") == []  # idempotent: the verdict sentence is negated

    supported = {"abstract": "Our results show that graph neural networks that focus solely on global graph structure "
                             "yield better molecular property prediction than local structure information.", "sections": {}}
    assert fix_hypothesis_claims(supported, HYP, "supported") == []


def test_writer_applies_the_verdict(tmp_path):
    import json
    from kiwis.agents import WriterAgent
    from kiwis.models.base import ChatMessage, ModelConfig
    from kiwis.orchestrator.pipeline import PipelineState
    prompts = []
    claim = ("Our results show that graph neural networks that focus solely on global graph structure yield better "
             "molecular property prediction performance than those that also incorporate local structure information.")

    class LLM:
        async def chat(self, messages, config):
            prompts.append(messages[-1].content)
            return ChatMessage("assistant", json.dumps({"title": "T", "abstract": claim, "sections": {"results": "R"}}))

    state = PipelineState(research_topic="t", hypothesis=HYP)
    state.execution_results = {"status": "success", "metrics": {"test_mae_baseline": 0.75, "test_mae_proposed": 1.64}}
    asyncio.run(WriterAgent(llm_provider=LLM(), model_config=ModelConfig(model_name="m"), output_dir=tmp_path).execute(state))
    content = state.paper_draft["content"]
    assert "HYPOTHESIS VERDICT" in prompts[0] and "do NOT support" in prompts[0]
    assert content["abstract"].startswith("The experiment does not support the hypothesis")
    assert content["hypothesis_fixes"][0]["original"] == claim


def test_proposed_method_identified_from_the_hypothesis():
    # real run: metrics named after the methods, not proposed/baseline
    metrics = {"test_mse_rf": 1.5288, "test_r2_rf": -0.042, "test_mse_attention": 5.8209, "test_r2_attention": -2.968}
    hyp = "Graph neural networks with attention mechanisms outperform those without attention mechanisms."
    assert hypothesis_outcome(metrics) is None  # nothing says which method is proposed
    outcome = hypothesis_outcome(metrics, hyp)
    assert outcome["verdict"] == "not_supported" and "MSE proposed 5.821 vs. best baseline 1.529" in outcome["detail"]
    assert "do NOT support" in hypothesis_verdict_note(metrics, hyp)
    # both methods named in the hypothesis, or none: no guess
    assert hypothesis_outcome({"mae_gat": 0.4, "mae_gcn": 0.5}, "GAT outperforms GCN on solubility") is None
    assert hypothesis_outcome({"mae_a": 0.4, "mae_b": 0.5}, "Attention helps.") is None
    # an explicit "proposed" name always wins over the hypothesis words
    assert hypothesis_outcome({"mae_proposed": 0.6, "mae_attention": 0.4}, "attention helps")["verdict"] == "not_supported"


def test_engineer_prompt_asks_for_method_suffixes():
    from kiwis.agents.engineer_agent import EngineerAgent
    prompt = EngineerAgent().system_prompt()
    assert "`proposed` for the method of the hypothesis" in prompt and "baseline_<short name>" in prompt
