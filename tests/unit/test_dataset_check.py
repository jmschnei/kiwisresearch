"""The paper must name the dataset the experiment really used, not the one the hypothesis guessed."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.papers.dataset_check import (dataset_mismatch, fix_dataset_mentions, hypothesis_dataset, mismatch_note,
                                        used_candidate, used_dataset)

HYP = "GCNs achieve better MAE than traditional graph-based methods on Molecular Projections dataset"
RESULTS = {"status": "success", "data_sources": ["HUBioDataLab/esol (verified dataset)"],
           "dataset_candidates": [{"name": "HUBioDataLab/esol (esol.csv)", "matched": "ESOL"},
                                  {"name": "lab/freesolv (freesolv.csv)", "matched": "FreeSolv"}]}


def test_hypothesis_dataset():
    assert hypothesis_dataset(HYP) == "Molecular Projections"
    assert hypothesis_dataset("A GAT achieves lower MAE than a random forest on molecular descriptors of ESOL.") == "ESOL"
    assert hypothesis_dataset("X beats Y on the QM9 benchmark.") == "QM9"
    for vague in ("X improves accuracy on unseen datasets.", "X helps on molecular property prediction tasks.",
                  "Sampling for graph neural networks in predicting molecular properties.", ""):
        assert hypothesis_dataset(vague) is None


def test_used_dataset():
    assert used_dataset(RESULTS) == "ESOL"  # the search name of the verified candidate
    assert used_dataset({"data_sources": ["Delaney solubility (https://x.org/a.csv)"]}) == "Delaney solubility"
    assert used_dataset({"data_sources": ["synthetic"]}) == "synthetic data"
    assert used_dataset({}) is None


def test_used_candidate():
    assert used_candidate(RESULTS) == "HUBioDataLab/esol (esol.csv)"
    mnist = {"data_sources": ["MNIST (OpenML id 554)"], "dataset_candidates": [
        {"name": "mnist_784 (OpenML id 554, version 1)"}, {"name": "Kuzushiji-MNIST (OpenML id 41982, version 1)"},
        {"name": "Fashion-MNIST (OpenML id 40996, version 1)"}, {"name": "x/MindBigData2022_MNIST_MU (test.csv)"}]}
    assert used_candidate(mnist) == "mnist_784 (OpenML id 554, version 1)"  # not every name containing "MNIST"
    assert used_candidate({**mnist, "data_sources": ["OpenML id 5540"]}) is None
    assert used_candidate({"data_sources": ["ESOL https://e.org/esol.csv"], "dataset_candidates": [{"name": "ESOL"}]}) == "ESOL"
    assert used_candidate({**RESULTS, "data_sources": ["synthetic data"]}) is None
    assert used_candidate({}) is None


def test_mismatch():
    assert dataset_mismatch(HYP, RESULTS) == ("Molecular Projections", "ESOL")
    assert dataset_mismatch("A beats B on ESOL.", RESULTS) is None  # the same dataset
    assert dataset_mismatch("A beats B on HUBioDataLab/esol.", RESULTS) is None
    assert "was NOT used" in mismatch_note(HYP, RESULTS) and mismatch_note("A beats B on ESOL.", RESULTS) == ""


def test_fix_only_where_the_paper_describes_its_experiment():
    paper = {"title": "GCNs on the Molecular Projections dataset",
             "abstract": "We evaluate GCNs on the Molecular Projections dataset. Results follow.",
             "sections": {"introduction": "Molecular Projections is popular (prior work).",
                          "related_work": "Others used Molecular-Projections.",
                          "experiments": "We train on molecular projections data splits.",
                          "conclusion": "On Molecular Projections, the GCN lost."}}
    fixes = fix_dataset_mentions(paper, HYP, RESULTS)
    assert paper["title"] == "GCNs on the ESOL dataset"
    assert paper["abstract"] == "We evaluate GCNs on the ESOL dataset. Results follow."
    assert paper["sections"]["experiments"] == "We train on the ESOL dataset data splits."
    assert paper["sections"]["conclusion"] == "On the ESOL dataset, the GCN lost."
    assert paper["sections"]["introduction"] == "Molecular Projections is popular (prior work)."  # untouched
    assert paper["sections"]["related_work"] == "Others used Molecular-Projections."
    assert {f["section"] for f in fixes} == {"title", "abstract", "experiments", "conclusion"}
    assert fix_dataset_mentions(paper, "A beats B on ESOL.", RESULTS) == []


def test_writer_gets_the_note_and_fixes_the_paper(tmp_path):
    from kiwis.agents import WriterAgent
    from kiwis.models.base import ChatMessage, ModelConfig
    from kiwis.orchestrator.pipeline import PipelineState
    prompts = []

    class LLM:
        async def chat(self, messages, config):
            prompts.append(messages[-1].content)
            return ChatMessage("assistant", json.dumps({"title": "T", "abstract": "Tested on Molecular Projections dataset.",
                                                        "sections": {"results": "R"}}))

    state = PipelineState(research_topic="t", hypothesis=HYP)
    state.execution_results = {**RESULTS, "metrics": {"test_mae_proposed": 0.8, "test_mae_baseline_rf": 0.66}}
    asyncio.run(WriterAgent(llm_provider=LLM(), model_config=ModelConfig(model_name="m"), output_dir=tmp_path).execute(state))
    content = state.paper_draft["content"]
    assert 'the hypothesis names "Molecular Projections", but the experiment used ESOL' in prompts[0]
    assert content["abstract"] == "Tested on the ESOL dataset." and content["dataset_fixes"][0]["with"] == "ESOL"


def test_used_dataset_is_the_loaded_datasets_name():
    """Real runs: a search for "electricity-consumption" found OpenML "electricity"; "adult" and "adult_income_p"
    were both candidates and the script loaded the second one."""
    assert used_dataset({"data_sources": ["OpenML electricity dataset (id 151)"],
                         "dataset_candidates": [{"name": "electricity (OpenML id 151, version 1)",
                                                 "matched": "electricity-consumption"}]}) == "electricity"
    assert used_dataset({"data_sources": ["adult_income_p (OpenML id 42104)"],
                         "dataset_candidates": [{"name": "adult (OpenML id 179, version 1)", "matched": "adult"},
                                                {"name": "adult_income_p (OpenML id 42104, version 1)",
                                                 "matched": "income"}]}) == "adult_income_p"


def test_trailing_data_is_replaced_with_the_name():
    """"Census Data" became "the adult dataset Data" in a real title."""
    results = {"data_sources": ["adult (OpenML id 179)"],
               "dataset_candidates": [{"name": "adult (OpenML id 179, version 1)", "matched": "adult"}]}
    paper = {"title": "Income Prediction from Census Data with Gradient Boosting",
             "abstract": "Census data is public. We use Census data splits.", "sections": {}}
    fix_dataset_mentions(paper, "GB achieves lower MAE than LR on Census data.", results)
    assert paper["title"] == "Income Prediction from the adult dataset with Gradient Boosting"
    assert paper["abstract"] == "The adult dataset is public. We use the adult dataset data splits."
