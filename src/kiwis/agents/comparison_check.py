"""Check comparison claims against the numbers they quote.

Small analyst models write sentences like "The proposed method outperforms the Random Forest in terms of MAE
(0.8492 vs 0.8227)", where the quoted numbers say the opposite (lower MAE is better). Such a sentence carries its own
evidence: a comparison verb, the metric, and "x vs y". This module checks the direction of every such claim and
rewrites the contradicted ones from the numbers, so the writer never copies them into the paper.
"""

from __future__ import annotations

import math
import re

from .data_analyst_agent import _HIGHER_IS_BETTER, _LOWER_IS_BETTER

_BETTER = re.compile(r"\b(?:outperform(?:s|ed|ing)?|surpass(?:es|ed)?|beats?|superior\s+to|"
                     r"(?:is|are|was|were|performs?|performed|did|does|do)\s+better\s+than|better\s+than)\b", re.I)
_WORSE = re.compile(r"\b(?:underperform(?:s|ed)?|inferior\s+to|(?:is|are|was|were|performs?|performed)\s+worse\s+than|"
                    r"worse\s+than)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|fails?\s+to|failed\s+to)\b|n't\b", re.I)
_NUMBER = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
_PAIR = re.compile(_NUMBER + r"\s*(?:vs\.?|versus|compared\s+(?:to|with)|against)\s*" + _NUMBER, re.I)
_OBJECT_END = re.compile(r"\s+(?:in\s+terms\s+of|on|with|for|across|by|regarding|according\s+to)\b|[,;.]|\(\s*-?\d", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def _last_kind(text: str) -> tuple[str, bool] | None:
    """The metric named last in ``text`` (closest before a number pair): (name, lower_is_better)."""
    for token in reversed([t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]):
        if token in _LOWER_IS_BETTER:
            return token, True
        if token in _HIGHER_IS_BETTER:
            return token, False
    return None


def _relation(x: float, y: float, lower: bool) -> str:
    if math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12):
        return "same"
    return "better" if (x < y) == lower else "worse"


def check_sentence(sentence: str) -> str | None:
    """None if the sentence makes no checkable comparison or its numbers agree with it; otherwise a corrected sentence
    stating what the numbers show."""
    better, worse = _BETTER.search(sentence), _WORSE.search(sentence)
    verb = min((m for m in (better, worse) if m), key=lambda m: m.start(), default=None)
    if verb is None:
        return None
    subject = sentence[:verb.start()]
    claimed = "better" if verb is better else "worse"
    if _NEGATION.search(subject[-25:]):  # "does not outperform"
        claimed = "not_" + claimed
    checks = []  # (kind, lower, x, y, actual relation)
    for pair in _PAIR.finditer(sentence, verb.end()):
        kind = _last_kind(sentence[verb.end():pair.start()]) or _last_kind(sentence[:pair.start()])
        if kind:
            x, y = float(pair.group(1)), float(pair.group(2))
            checks.append((kind[0], kind[1], x, y, _relation(x, y, kind[1])))
    if not checks:
        return None
    contradicted = any(
        (claimed == "better" and rel != "better") or (claimed == "worse" and rel != "worse")
        or (claimed == "not_better" and rel == "better") or (claimed == "not_worse" and rel == "worse")
        for *_, rel in checks)
    if not contradicted:
        return None
    subj = re.sub(r"\s+(?:does|do|did|is|are|was|were)?\s*(?:not|never)?\s*$", "", subject.strip(), flags=re.I).strip()
    rest = sentence[verb.end():]
    end = _OBJECT_END.search(rest)
    obj = (rest[:end.start()] if end else rest).strip() or "the compared method"
    words = {"better": "is better than", "worse": "is worse than", "same": "performs the same as"}
    parts = [f"{words[rel]} {obj} on {kind.upper()} ({x:g} vs {y:g}, {'lower' if lower else 'higher'} is better)"
             for kind, lower, x, y, rel in checks]
    return f"{subj or 'The method'} " + "; it ".join(parts) + "."


def check_conclusions(conclusions: list) -> tuple[list, list[dict]]:
    """Conclusions with contradicted comparison sentences rewritten from their own numbers.
    Returns (conclusions, [{"original", "corrected"}])."""
    out, fixes = [], []
    for item in conclusions or []:
        if not isinstance(item, str):
            out.append(item)
            continue
        sentences = _SENTENCE.split(item)
        changed = False
        for i, s in enumerate(sentences):
            corrected = check_sentence(s)
            if corrected:
                fixes.append({"original": s, "corrected": corrected})
                sentences[i] = corrected
                changed = True
        out.append(" ".join(sentences) if changed else item)
    return out, fixes
