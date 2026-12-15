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


# the fraud run of 2026-12-13: the script loaded OpenML 1597 but labelled it with a Hugging Face repository, and the
# writer invented "300,000 transactions with 24 features"
FRAUD = {
    "status": "success",
    "data_sources": ["Jeffrey-Verdiere/Creditcard (OpenML id 1597)"],
    "dataset_candidates": [
        {"name": "creditcard (OpenML id 1597, version 1)", "url": "https://www.openml.org/d/1597", "rows": 284807,
         "columns": 31, "matched": "creditcard"},
        {"name": "JEFFREY-VERDIERE/Creditcard (creditcard.csv)", "url": "https://huggingface.co/x", "rows": None,
         "columns": 31, "matched": "creditcard"}],
    "stdout": "DATA_SOURCE: Jeffrey-Verdiere/Creditcard (OpenML id 1597)\nDataset shape: (284807, 31)\n"
              "Train set size: 16000\nValidation set size: 2000\nTest set size: 2000\n",
}


def test_dataset_facts_come_from_the_loaded_candidate_and_the_printed_sizes():
    from kiwis.papers.dataset_check import dataset_facts, facts_note
    facts = dataset_facts(FRAUD)
    assert facts["name"] == "creditcard (OpenML id 1597)" and facts["url"] == "https://www.openml.org/d/1597"
    assert (facts["rows"], facts["columns"]) == (284807, 31)
    assert facts["splits"] == {"training": 16000, "validation": 2000, "test": 2000}
    note = facts_note(FRAUD)
    assert "284,807 rows and 31 columns" in note and "used a random subset of 20,000 of them" in note
    assert "labelled it \"Jeffrey-Verdiere/Creditcard" in note
    assert dataset_facts({**FRAUD, "data_sources": ["synthetic"]}) == {} and facts_note({}) == ""


def test_invented_sizes_and_wrong_repository_are_replaced():
    from kiwis.papers.dataset_check import fix_dataset_facts
    paper = {"title": "T", "abstract": "We compare methods on the Jeffrey-Verdiere/Creditcard dataset.",
             "sections": {"introduction": "Fraud data often has 300,000 transactions.",
                          "experiments": "We used the Jeffrey-Verdiere/Creditcard dataset (OpenML id 1597).\n"
                                         "The dataset consists of 300,000 transactions with 24 features. "
                                         "It has 492 fraudulent transactions. We test on 2,000 samples with 30 "
                                         "features. The F1 was 0.5481.\n\nAbout 285k rows were available."}}
    fixes = fix_dataset_facts(paper, FRAUD)
    exp = paper["sections"]["experiments"]
    assert "Jeffrey" not in paper["abstract"] + exp and "the creditcard dataset (OpenML id 1597)" in exp
    assert "300,000" not in exp and exp.count("The dataset has 284,807 rows and 31 columns") == 1
    # measured or class-specific numbers stay, as do the paragraph breaks
    for kept in ("492 fraudulent transactions", "2,000 samples with 30 features", "0.5481", "\n\nAbout 285k rows"):
        assert kept in exp
    assert paper["sections"]["introduction"] == "Fraud data often has 300,000 transactions."  # not this experiment
    assert {f["replaced"] for f in fixes} >= {"Jeffrey-Verdiere/Creditcard",
                                              "The dataset consists of 300,000 transactions with 24 features."}


def test_writer_and_reviewer_get_the_dataset_facts():
    from kiwis.agents.reviewer_agent import ReviewerAgent
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="fraud")
    state.execution_results.update({**FRAUD, "metrics": {"f1_proposed": 0.5, "f1_baseline": 0.4}})
    block, facts = WriterAgent._results_block(state), ReviewerAgent._facts(state)
    for text in (block, facts):
        assert "DATASET FACTS" in text and "Data actually used: creditcard (OpenML id 1597)" in text


def test_a_shape_printed_after_subsampling_is_the_subset_not_the_dataset():
    """Fraud run of 2026-12-15: the script printed the shape after df.sample(20000), and the paper said the dataset
    has 20,000 rows. The dataset is the candidate's 284,807 rows; 20,000 is the subset the run used."""
    from kiwis.papers.dataset_check import dataset_facts, facts_note
    results = {**FRAUD, "stdout": "Dataset shape: (20000, 31)\n"}
    facts = dataset_facts(results)
    assert (facts["rows"], facts["used_rows"], facts["columns"]) == (284807, 20000, 31)
    assert "The dataset has 284,807 rows and 31 columns; the experiment used a random subset of 20,000 of them." \
        in facts_note(results)
