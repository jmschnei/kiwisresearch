"""The paper must describe the models the code really trained, not the ones the plan named."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.papers.method_check import code_models, method_mismatches, mismatch_facts, models_note

CODE = """from sklearn.ensemble import RandomForestClassifier
class SingleColumnRF:
    pass
rf = RandomForestClassifier(n_estimators=100, random_state=seed)
pre = ColumnTransformer([("num", SimpleImputer(), cols)])
"""


def test_code_models_lists_estimators_and_own_classes():
    assert code_models(CODE) == ["RandomForestClassifier", "SingleColumnRF (defined in the script)"]
    assert "RandomForestClassifier" in models_note(CODE) and models_note("print(1)") == ""


def test_planned_model_that_the_code_never_uses_is_reported():
    """Fraud run of 2026-12-13: a "LightGBM-based feature extractor" in the paper, random forests in the code."""
    paper = {"abstract": "We study LightGBM-based feature extraction for fraud detection.",
             "sections": {
                 "related_work": "LightGBM \\cite{ke2017} is a popular gradient boosting library.",
                 "methodology": "We propose a LightGBM-based feature extractor. A random forest classifies.",
                 "experiments": "LightGBM is not installed, so a random forest is used instead of LightGBM. "
                                "Recent studies have proposed transformers for this task. "
                                "The ColumnTransformer imputes missing values."}}
    found = method_mismatches(paper, CODE)
    assert [(m["family"], m["section"]) for m in found] == [("LightGBM", "abstract"), ("LightGBM", "methodology")]
    assert "METHOD MISMATCH" in mismatch_facts(found) and mismatch_facts([]) == ""
    assert method_mismatches(paper, "") == []


def test_mismatches_reach_the_reviewer_and_the_dashboard():
    from kiwis.agents.reviewer_agent import ReviewerAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="fraud")
    state.execution_results.update(status="success", metrics={"f1_proposed": 0.5, "f1_baseline": 0.4})
    state.artifacts["experiment_code"] = CODE
    state.paper_draft["content"] = {"method_mismatches": [{"family": "LightGBM", "section": "methodology",
                                                           "sentence": "We propose a LightGBM-based extractor."}]}
    facts = ReviewerAgent._facts(state)
    assert "MODELS IN THE CODE" in facts and "METHOD MISMATCH" in facts and "LightGBM-based extractor" in facts
