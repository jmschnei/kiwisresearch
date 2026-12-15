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


# ---- dataset facts: name and sizes of the data the experiment really used ------------------------------------------

_SHAPE = re.compile(r"(?i)shape\W{0,4}\(\s*(\d+)\s*,\s*(\d+)\s*\)")
_SPLIT = re.compile(r"(?im)^\W*(?:x_)?(train(?:ing)?|val(?:id(?:ation)?)?|dev|test(?:ing)?)(?:[ _]?(?:set|split|data))?"
                    r"(?:[ _]?(?:size|samples|rows|shape))?\s*[:=]\s*\(?\s*(\d+)")
_SPLIT_NAMES = {"train": "training", "training": "training", "val": "validation", "valid": "validation",
                "validation": "validation", "dev": "validation", "test": "test", "testing": "test"}


def _fmt(n: int) -> str:
    return f"{n:,}"


def dataset_facts(results: dict) -> dict:
    """What is known about the data the experiment used: {"name", "url", "rows", "columns", "label", "splits"}.
    The name and URL come from the verified candidate it loaded (``used_candidate``), so a wrong label in the
    script's DATA_SOURCE line ("Jeffrey-Verdiere/Creditcard (OpenML id 1597)") does not reach the paper; the size from
    the shape the script printed, else the candidate's; the splits from lines such as ``Train set size: 16000``.
    Empty for synthetic or unknown data."""
    sources = results.get("data_sources") or []
    if not sources or "synthetic" in sources[0].lower():
        return {}
    facts: dict = {"label": sources[0], "splits": {}}
    chosen = used_candidate(results)
    candidate = next((c for c in results.get("dataset_candidates") or []
                      if isinstance(c, dict) and c.get("name") == chosen), None)
    if candidate:
        facts.update(name=re.sub(r",\s*version \d+\)", ")", candidate["name"]), url=candidate.get("url"),
                     rows=candidate.get("rows"), columns=candidate.get("columns"))
    stdout = results.get("stdout") or ""
    if shape := _SHAPE.search(stdout):
        rows, columns = int(shape.group(1)), int(shape.group(2))
        if facts.get("rows") and rows < facts["rows"]:
            facts["used_rows"] = rows  # printed after subsampling: the dataset is larger than what the run used
        else:
            facts["rows"] = rows
        facts["columns"] = columns
    for name, n in _SPLIT.findall(stdout):
        facts["splits"].setdefault(_SPLIT_NAMES[name.lower()], int(n))
    return facts if (facts.get("name") or facts.get("rows") or facts["splits"]) else {}


def _facts_sentence(facts: dict) -> str:
    """One sentence stating the dataset's size and the split sizes, from ``dataset_facts``."""
    parts = []
    if facts.get("rows"):
        parts.append(f"The dataset has {_fmt(facts['rows'])} rows"
                     + (f" and {facts['columns']} columns" if facts.get("columns") else ""))
    splits = facts.get("splits") or {}
    detail = ", ".join(f"{_fmt(n)} for {'testing' if k == 'test' else k}" for k, n in splits.items())
    used = facts.get("used_rows") or sum(splits.values())
    if used and facts.get("rows") and used < facts["rows"]:
        parts.append(f"the experiment used a random subset of {_fmt(used)} of them" + (f" ({detail})" if detail else ""))
    elif detail:
        parts.append(f"the experiment split it into {detail}")
    if not parts:
        return ""
    text = "; ".join(parts) + "."
    return text[0].upper() + text[1:]


def facts_note(results: dict) -> str:
    """A fact block for the writer and the reviewer: the dataset's exact name and its measured sizes."""
    facts = dataset_facts(results)
    if not facts:
        return ""
    name = facts.get("name")
    lines = ["DATASET FACTS (measured from the run; the ONLY dataset name and sizes you may write):"]
    if name:
        lines.append(f"- Name: {name}" + (f", {facts['url']}" if facts.get("url") else "")
                     + (f" (the script labelled it \"{facts['label']}\": use the name above)"
                        if name.split(" (")[0].lower() != facts["label"].split(" (")[0].strip().lower() else ""))
    if sentence := _facts_sentence(facts):
        lines.append("- " + sentence)
    lines.append("Do not write any other number of rows, samples, transactions, features or columns.")
    return "\n".join(lines)


_SIZE_NOUN = (r"rows|samples|instances|records|transactions|examples|observations|entries|data\s+points|"
              r"features|columns|variables|attributes|predictors")
_SIZE_ADJ = r"(?:total|numerical|numeric|input|anonymi[sz]ed|raw|original|labell?ed|tabular|credit\s+card|pca)"
_SIZE_CLAIM = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k|thousand|million|m)?\s+"
                         rf"(?:{_SIZE_ADJ}\s+){{0,2}}(?:{_SIZE_NOUN})\b", re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])(?=\s)")  # zero-width: joining the pieces gives the text back


def _claimed(number: str, scale: str) -> float:
    value = float(number.replace(",", ""))
    return value * {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6}.get((scale or "").lower(), 1)


def _known_sizes(facts: dict) -> list[int]:
    known = [facts.get("rows"), facts.get("columns")]
    if facts.get("columns"):
        known.append(facts["columns"] - 1)  # features without the label
    splits = list((facts.get("splits") or {}).values())
    known += [facts.get("used_rows")] + splits + [sum(splits)] + [a + b for i, a in enumerate(splits) for b in splits[i + 1:]]
    return [int(n) for n in known if n]


def fix_dataset_facts(paper: dict, results: dict) -> list[dict]:
    """In the abstract and the sections about this experiment (in place): replace the names of verified datasets the
    experiment did NOT load (and a wrong repository in the script's label) with the one it loaded, and replace
    sentences that state a dataset size the run did not measure ("300,000 transactions with 24 features") with the
    measured sizes. Returns [{"section", "replaced", "with", "count"}], like ``fix_dataset_mentions``."""
    facts = dataset_facts(results)
    if not facts:
        return []
    fixes: list[dict] = []
    name = facts.get("name")
    short = name.split(" (")[0] if name else None
    wrong = []
    if short:
        for c in results.get("dataset_candidates") or []:
            repo = str(c.get("name", "") if isinstance(c, dict) else "").split(" (")[0]
            if "/" in repo and repo.lower() != short.lower():
                wrong.append(repo)
        label_repo = facts["label"].split(" (")[0].strip()
        if "/" in label_repo and short.lower() not in label_repo.lower():
            wrong.append(label_repo)
    names = (re.compile(r"(?<![\w/-])(?:" + "|".join(re.escape(w) for w in sorted(set(wrong), key=len, reverse=True))
                        + r")(?![\w/-])", re.I) if wrong else None)
    known = _known_sizes(facts)
    sentence = _facts_sentence(facts)

    def bad_size(text: str) -> str | None:
        for m in _SIZE_CLAIM.finditer(text):
            value = _claimed(m.group(1), m.group(2))
            if value >= 2 and not any(abs(value - k) <= 0.01 * k for k in known):
                return m.group(0)
        return None

    def fix(text: str, where: str) -> str:
        if not isinstance(text, str):
            return text
        if names:
            text, count = names.subn(lambda m: (fixes.append({"section": where, "replaced": m.group(0),
                                                              "with": short, "count": 1}) or short), text)
        if not (known and sentence):
            return text
        out, stated = [], sentence in text
        for s in _SENTENCE_END.split(text):
            claim = bad_size(s) if s.strip() else None
            if claim:
                fixes.append({"section": where, "replaced": s.strip(), "with": "" if stated else sentence,
                              "count": 1})
                lead = s[:len(s) - len(s.lstrip())]
                out.append("" if stated else lead + sentence)
                stated = True
            else:
                out.append(s)
        return "".join(out)

    paper["abstract"] = fix(paper.get("abstract", ""), "abstract")
    for section, text in list((paper.get("sections") or {}).items()):
        if any(section.lower().startswith(s) for s in EXPERIMENT_SECTIONS):
            paper["sections"][section] = fix(text, section)
    return fixes
