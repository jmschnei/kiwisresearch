"""Keep the paper's dataset consistent with the data the experiment really used.

Hypotheses have the form "... on <dataset>", and small ideation models invent or guess the dataset ("Molecular
Projections dataset"). The engineer then uses a real, verified one (ESOL), but the writer copies the hypothesis'
name into the paper. This module finds the dataset named by the hypothesis and the one actually used, and replaces
the wrong name in the parts of the paper that describe this experiment.
"""

from __future__ import annotations

import re
from typing import Optional

# sections that describe this paper's own experiment; introduction and related work may name other datasets
EXPERIMENT_SECTIONS = ("abstract", "method", "methodology", "methods", "approach", "experiment", "experiments",
                       "experimental_setup", "setup", "results", "analysis", "discussion", "conclusion", "conclusions",
                       "evaluation", "limitations")
_ON = re.compile(r"\bon\s+(?:the\s+)?(?:molecular\s+descriptors\s+of\s+)?"
                 r"([A-Za-z0-9][\w\-./() ]{1,60}?)(?:\s+(?:dataset|data\s*set|benchmark|data))?\s*\.?\s*$", re.I)
_GENERIC = {"molecular property prediction", "molecular property prediction tasks", "molecular properties",
            "classification", "regression", "prediction", "real data", "tabular data"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def hypothesis_dataset(hypothesis: str) -> Optional[str]:
    """The dataset named at the end of a comparative hypothesis ("... on the Molecular Projections dataset" ->
    "Molecular Projections"); None if there is none or it is generic ("molecular property prediction")."""
    match = _ON.search((hypothesis or "").strip())
    if not match:
        return None
    name = match.group(1).strip(" .")
    name = re.sub(r"\s+(?:dataset|data\s*set|benchmark)$", "", name, flags=re.I).strip()
    if not name or name.lower() in _GENERIC or len(_norm(name)) < 3:
        return None
    if re.search(r"\b(?:tasks?|datasets|problems|benchmarks|unseen|various|several|multiple|different)\b", name, re.I):
        return None  # "on unseen datasets", "on molecular property prediction tasks": not a dataset name
    return name


def used_dataset(results: dict) -> Optional[str]:
    """A short name for the data the experiment used: the search name of the verified candidate it loaded ("ESOL"),
    else the script's DATA_SOURCE text without URLs; "synthetic data" for synthetic data; None if unknown."""
    sources = results.get("data_sources") or []
    if not sources:
        return None
    source = sources[0]
    if "synthetic" in source.lower():
        return "synthetic data"
    candidates = sorted(results.get("dataset_candidates") or [],  # "adult_income_p" before "adult"
                        key=lambda c: -len(str(c.get("name", "")).split(" (")[0]))
    for c in candidates:
        repo = str(c.get("name", "")).split(" (")[0]
        if repo and repo.lower() in source.lower():
            short = repo.split("/")[-1]
            matched = str(c.get("matched") or "")
            # the search name keeps its spelling ("ESOL" for HUBioDataLab/esol), but only if it is this dataset's
            # name: "electricity-consumption" found "electricity", "income" found "adult_income_p"
            return matched if matched and _norm(matched) == _norm(short) else short
    text = re.sub(r"\s*\([^)]*\)", "", source)  # parentheticals first: they often hold the URL
    text = re.sub(r"https?://\S+", "", text).strip(" ,;:-")
    return text or None


def used_candidate(results: dict) -> Optional[str]:
    """The name of the verified candidate the experiment loaded: the one whose OpenML id or repository its DATA_SOURCE
    names; None for synthetic data or a source that is none of the candidates. Not a substring of the dataset name:
    "MNIST" must not pick Fashion-MNIST or Kuzushiji-MNIST as well."""
    sources = results.get("data_sources") or []
    if not sources or "synthetic" in sources[0].lower():
        return None
    source = sources[0].lower()
    names = [str(c.get("name", "")) for c in results.get("dataset_candidates") or [] if isinstance(c, dict)]
    for name in names:
        m = re.search(r"openml id (\d+)", name, re.IGNORECASE)
        if m and re.search(rf"openml id {m.group(1)}\b", source):
            return name
    for name in sorted(names, key=lambda n: -len(n.split(" (")[0])):  # "adult_income_p" before "adult"
        repo = name.split(" (")[0].lower()
        if "/" in repo and repo in source:
            return name
    # a bare name ("ESOL https://..."): only as a whole word, and only when it names one candidate
    named = [n for n in names if n.split(" (")[0]
             and re.search(rf"(?<![\w-]){re.escape(n.split(' (')[0].lower())}(?![\w-])", source)]
    return named[0] if len(named) == 1 else None


def dataset_mismatch(hypothesis: str, results: dict) -> Optional[tuple[str, str]]:
    """(name in the hypothesis, dataset actually used) when they differ, else None."""
    named, used = hypothesis_dataset(hypothesis), used_dataset(results)
    if not named or not used:
        return None
    n, u = _norm(named), _norm(used)
    source = _norm(" ".join(results.get("data_sources") or []))
    if n in u or u in n or n in source:
        return None
    return named, used


def mismatch_note(hypothesis: str, results: dict) -> str:
    """A fact line for the writer and the reviewer (empty when the hypothesis' dataset is the one used)."""
    mismatch = dataset_mismatch(hypothesis, results)
    if not mismatch:
        return ""
    named, used = mismatch
    return (f"DATASET: the hypothesis names \"{named}\", but the experiment used {used}. \"{named}\" was NOT used: "
            f"never say the experiments ran on it; describe the hypothesis as tested on {used}.")


def fix_dataset_mentions(paper: dict, hypothesis: str, results: dict) -> list[dict]:
    """Replace the hypothesis' unused dataset name with the dataset actually used in the title, the abstract and the
    sections about this experiment (in place). Returns [{"section", "replaced", "with", "count"}]."""
    mismatch = dataset_mismatch(hypothesis, results)
    if not mismatch:
        return []
    named, used = mismatch
    words = [re.escape(w) for w in named.split()]
    pattern = re.compile(r"(?<![\w-])(?:the\s+)?" + r"[\s\-_]*".join(words) + r"(?:\s+(?:dataset|data\s*set|benchmark|data(?![ \t]+(?:splits?|points?|sets?|samples?|distributions?)\b))\b)?(?![\w-])",
                         re.IGNORECASE)
    replacement = "synthetic data" if used == "synthetic data" else f"the {used} dataset"
    fixes = []

    def fix(text: str, where: str) -> str:
        if not isinstance(text, str):
            return text
        def repl(m: re.Match) -> str:  # "The ..." at the start of a sentence
            before = m.string[:m.start()].rstrip()
            starts = not before or before.endswith((".", "!", "?", ":", "\n"))
            return replacement[:1].upper() + replacement[1:] if starts else replacement
        new, count = pattern.subn(repl, text)
        if count:
            fixes.append({"section": where, "replaced": named, "with": used, "count": count})
        return new

    paper["title"] = fix(paper.get("title", ""), "title")
    paper["abstract"] = fix(paper.get("abstract", ""), "abstract")
    for name, text in list((paper.get("sections") or {}).items()):
        if any(name.lower().startswith(s) for s in EXPERIMENT_SECTIONS):
            paper["sections"][name] = fix(text, name)
    return fixes
