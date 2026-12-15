"""Keep the paper's description of the methods consistent with the code that produced the results.

The writer sees the experiment plan, and plans name models the sandbox does not have (LightGBM, XGBoost, torch
networks): the engineer then implements the closest available equivalent, but the paper describes the plan. In the
fraud run of 2026-12-13 the paper presented a "LightGBM-based feature extractor" while the script used random forests
only. This module lists the models the script really uses and finds model families the paper attributes to this
experiment that the script never touches.
"""

from __future__ import annotations

import re

# (family, how the paper names it, how code that uses it looks)
FAMILIES: list[tuple[str, re.Pattern, re.Pattern]] = [(name, re.compile(paper, re.I), re.compile(code)) for name, paper, code in [
    ("LightGBM", r"\blight\s?gbm\b|\blgbm\b", r"(?i)lightgbm|lgbm"),
    ("XGBoost", r"\bxgboost\b", r"(?i)xgboost|xgb"),
    ("CatBoost", r"\bcatboost\b", r"(?i)catboost"),
    ("random forest", r"\brandom[\s-]forests?\b", r"RandomForest"),
    ("gradient boosting", r"\bgradient[\s-]boost(?:ing|ed)\b|\bgbdt\b",
     r"GradientBoosting|(?i:xgb|lgbm|lightgbm|catboost)"),
    ("support vector machine", r"\bsvms?\b|\bsupport[\s-]vector", r"SVC|SVR|SVM"),
    ("logistic regression", r"\blogistic[\s-]regression\b", r"LogisticRegression|SGDClassifier"),
    ("k-nearest neighbours", r"\bk[\s-]?nn\b|\bnearest[\s-]neighbou?rs?\b", r"KNeighbors|NearestNeighbors|LocalOutlierFactor"),
    ("isolation forest", r"\bisolation[\s-]forests?\b", r"IsolationForest"),
    ("neural network", r"\bneural[\s-]net(?:work)?s?\b|\bmlps?\b|\bmulti-?layer\s+perceptrons?\b|\bdeep\s+learning\b",
     r"MLP|(?i:torch|keras|tensorflow|def forward|relu|sigmoid|softmax)"),
    ("transformer", r"\btransformer(?:s|-based)?\b|\bself-attention\b|\battention\s+mechanisms?\b",
     r"(?i)attention|(?<![A-Za-z])transformer\b"),
    ("recurrent network", r"\blstms?\b|\bgrus?\b|\brnns?\b|\brecurrent\s+neural\b", r"(?i)lstm|\bgru\b|rnn|recurrent"),
    ("convolutional network", r"\bcnns?\b|\bconvolutional\b", r"(?i)conv"),
    ("graph neural network", r"\bgnns?\b|\bgcns?\b|\bgraph\s+(?:neural|convolutional|attention)\b",
     r"(?i)gnn|gcn|adjacency|graph"),
    ("autoencoder", r"\bauto-?encoders?\b", r"(?i)auto-?encoder|reconstruct"),
]]

# sections about this paper's own method and experiment (introduction and related work discuss other work)
METHOD_SECTIONS = ("abstract", "method", "methodology", "methods", "approach", "experiment", "experiments",
                   "experimental_setup", "setup", "results", "implementation")
# a sentence that says a model was NOT used or was replaced is honest, not a mismatch
_HONEST = re.compile(r"\b(?:instead\s+of|in\s+place\s+of|not\s+(?:available|installed|used)|unavailable|"
                     r"substitut\w*|replac\w*|approximat\w*|stand-?in|equivalent|future\s+work|could\s+be)\b", re.I)
# a sentence about other work ("Recent studies have proposed ...") is not about this experiment
_OTHER_WORK = re.compile(r"\b(?:recent|previous|prior|existing|other|earlier)\s+(?:\w+\s+)?(?:studies|works?|research|"
                         r"advances|approaches|methods|literature)\b|\bha(?:ve|s)\s+been\s+(?:proposed|used|applied|"
                         r"shown|explored)\b", re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_MODEL_CALL = re.compile(r"\b([A-Z]\w*(?:Classifier|Regressor|Regression|SVC|SVR|NB|Forest|OutlierFactor|KMeans|"
                         r"Lasso|Ridge|ElasticNet|Perceptron|NearestNeighbors))\s*\(")
_CLASS_DEF = re.compile(r"(?m)^class\s+(\w+)")


def code_models(code: str) -> list[str]:
    """The model classes the script instantiates (scikit-learn estimators) and the classes it defines itself."""
    code = code or ""
    found = list(dict.fromkeys(_MODEL_CALL.findall(code)))
    found += [f"{name} (defined in the script)" for name in dict.fromkeys(_CLASS_DEF.findall(code))]
    return found


def models_note(code: str) -> str:
    """A fact line for the writer and the reviewer: what the code really trains."""
    models = code_models(code)
    if not models:
        return ""
    return ("MODELS IN THE CODE (what produced the results): " + ", ".join(models) + ". Describe the methods as "
            "these models; if the plan named a model that is not among them (LightGBM, XGBoost, deep networks are not "
            "installed in the sandbox), say that the experiment used the model above instead.")


def method_mismatches(paper: dict, code: str) -> list[dict]:
    """Model families that the abstract or the method/experiment/results sections attribute to this experiment but
    the code never uses: [{"family", "section", "sentence"}], one per family and section. Sentences about other work
    (a citation, "recent studies have proposed ...") or saying the model was replaced or not available are skipped.
    [] without code."""
    if not code:
        return []
    missing = [(name, paper_re) for name, paper_re, code_re in FAMILIES if not code_re.search(code)]
    parts = [("abstract", paper.get("abstract", ""))] + [
        (name, text) for name, text in (paper.get("sections") or {}).items()
        if any(name.lower().startswith(s) for s in METHOD_SECTIONS)]
    found = []
    for section, text in parts:
        if not isinstance(text, str):
            continue
        for family, paper_re in missing:
            for sentence in _SENTENCE_END.split(text):
                if (paper_re.search(sentence) and "\\cite" not in sentence
                        and not _HONEST.search(sentence) and not _OTHER_WORK.search(sentence)):
                    found.append({"family": family, "section": section, "sentence": sentence.strip()[:300]})
                    break
    return found


def mismatch_facts(mismatches: list[dict]) -> str:
    """The mismatches as ground truth for the reviewer."""
    if not mismatches:
        return ""
    lines = [f"- {m['family']} ({m['section']}): \"{m['sentence']}\"" for m in mismatches[:6]]
    return ("METHOD MISMATCH: the paper attributes these models to the experiment, but the code never uses them:\n"
            + "\n".join(lines) + "\nThe paper must describe the models in the code.")
