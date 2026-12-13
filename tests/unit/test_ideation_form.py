"""Generated hypotheses must be testable comparisons ("A achieves better M than B on D")."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.agents.ideation_agent import IdeationAgent, from_parts, is_comparative
from kiwis.models.base import ChatMessage, ModelConfig
from kiwis.orchestrator.pipeline import PipelineState

VAGUE = "Graph neural networks initialized with different node embedding algorithms exhibit varying performance."
GOOD = "A graph attention network achieves lower MAE than a random forest on ESOL."


def test_is_comparative():
    assert is_comparative(GOOD)
    assert is_comparative("GNNs with attention outperform those without attention in predicting molecular properties.")
    assert is_comparative("Attention improves accuracy compared to traditional GNNs.")
    assert not is_comparative(VAGUE)
    assert not is_comparative("The use of attention mechanisms improves molecular property prediction accuracy.")
    assert not is_comparative("We explore whether attention is better than pooling.")
    assert not is_comparative("")


def test_from_parts():
    assert from_parts({"proposed_method": "a GAT", "baseline": "a random forest", "metric": "MAE", "dataset": "ESOL."}) \
        == "A GAT achieves better MAE than a random forest on ESOL."
    assert from_parts({"proposed_method": "GAT", "baseline": ""}) == ""
    assert from_parts({"proposed_method": "GAT", "baseline": "gat"}) == ""


class _LLM:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    async def chat(self, messages, config):
        self.prompts.append(messages[-1].content)
        return ChatMessage("assistant", self.replies.pop(0))


def _run(*replies):
    llm, state = _LLM(*replies), PipelineState(research_topic="molecules")
    out = asyncio.run(IdeationAgent(llm_provider=llm, model_config=ModelConfig(model_name="m")).execute(state))
    return state, out, llm


def _reply(*hyps, top=0):
    return json.dumps({"hypotheses": list(hyps), "top_hypothesis_index": top})


def test_selection_order():
    state, out, llm = _run(_reply({"hypothesis": GOOD}))
    assert state.hypothesis == GOOD and out.data["hypothesis_form"] == "comparative" and len(llm.prompts) == 1

    state, out, _ = _run(_reply({"hypothesis": VAGUE}, {"hypothesis": GOOD}))
    assert state.hypothesis == GOOD and out.data["hypothesis_form"] == "comparative_alternative"

    state, out, _ = _run(_reply({"hypothesis": VAGUE, "proposed_method": "Node2vec initialization",
                                 "baseline": "random initialization", "metric": "RMSE", "dataset": "FreeSolv"}))
    assert state.hypothesis == "Node2vec initialization achieves better RMSE than random initialization on FreeSolv."
    assert out.data["hypothesis_form"] == "built_from_fields"


def test_reformulation_and_fallback():
    state, out, llm = _run(_reply({"hypothesis": VAGUE}), json.dumps({"hypothesis": GOOD}))
    assert state.hypothesis == GOOD and out.data["hypothesis_form"] == "reformulated"
    assert VAGUE in llm.prompts[1] and "<proposed method> achieves better" in llm.prompts[1]

    # the reformulation is still vague (twice: answer + reformat retry): the original is kept and flagged
    state, out, _ = _run(_reply({"hypothesis": VAGUE}), json.dumps({"hypothesis": VAGUE}))
    assert state.hypothesis == VAGUE and out.data["hypothesis_form"] == "not_comparative"


def test_fit_metric_uses_accuracy_for_classification():
    from kiwis.agents.ideation_agent import fit_metric
    digits = "handwritten digit classification with small neural networks"
    assert fit_metric("Pruning achieves lower Mean Absolute Error (MAE) than random pruning on MNIST.", digits) == \
        "Pruning achieves higher accuracy than random pruning on MNIST."
    assert fit_metric("A achieves better RMSE than B on transactions.", "credit card fraud detection") == \
        "A achieves higher accuracy than B on transactions."
    # a number to predict keeps its error metric
    assert fit_metric("A achieves better MAE than B.", "short-term forecasting of electricity consumption") == \
        "A achieves better MAE than B."
    assert fit_metric("A achieves higher F1 than B.", digits) == "A achieves higher F1 than B."


def test_ideation_is_shown_the_datasets_found_for_the_topic():
    """Without them a model named German Credit (credit risk) for a credit-card fraud topic. The search starts from
    the dataset names a model knows for the task: the topic's words alone found a synthetic time series for an
    intrusion topic."""
    from types import SimpleNamespace
    seen = []

    async def finder(plan, topic, hypothesis, names=()):
        seen.append((plan, topic, hypothesis, list(names)))
        return [SimpleNamespace(name="creditcard (OpenML id 1597, version 1)", target="Class", rows=284807)]

    async def broken(plan, topic, hypothesis, names=()):
        raise RuntimeError("offline")

    topic, names = "credit card fraud detection", json.dumps({"datasets": ["creditcard"]})
    llm, state = _LLM(names, _reply({"hypothesis": GOOD})), PipelineState(research_topic=topic)
    asyncio.run(IdeationAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), dataset_finder=finder).execute(state))
    assert seen == [({}, topic, "", ["creditcard"])] and topic in llm.prompts[0]
    assert "creditcard (OpenML id 1597, version 1): target column Class, 284807 rows" in llm.prompts[1]
    assert state.execution_results["ideation_dataset_candidates"] == ["creditcard (OpenML id 1597, version 1)"]
    assert state.execution_results["ideation_dataset_search_names"] == ["creditcard"]

    llm, state = _LLM(names, _reply({"hypothesis": GOOD})), PipelineState(research_topic=topic)
    asyncio.run(IdeationAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), dataset_finder=broken).execute(state))
    assert "Public datasets found" not in llm.prompts[1] and state.hypothesis  # still runs
    _, _, llm = _run(_reply({"hypothesis": GOOD}))  # no finder (offline sandbox): no list, no extra call
    assert "Public datasets found" not in llm.prompts[0] and len(llm.prompts) == 1


def test_ideation_asks_the_given_namer_for_dataset_names():
    """The factory passes a namer on the engineer's larger model; the ideation model is then asked only once."""
    seen = []

    async def namer(topic):
        return ["KDDCup99", "NSL-KDD"]

    async def finder(plan, topic, hypothesis, names=()):
        seen.append(list(names))
        return []

    llm, state = _LLM(_reply({"hypothesis": GOOD})), PipelineState(research_topic="network intrusion detection")
    asyncio.run(IdeationAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), dataset_finder=finder,
                              dataset_namer=namer).execute(state))
    assert seen == [["KDDCup99", "NSL-KDD"]] and len(llm.prompts) == 1
