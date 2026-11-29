"""Keep the paper from stating the hypothesis as a finding when the experiment did not support it.

Small writer models restate the hypothesis as a result ("Our results show that X ...") even when they are told the
results contradict it. This check finds such sentences deterministically (a result phrase, most of the hypothesis'
content words, no negation) and replaces them with a fixed sentence that states the computed verdict.
"""

from __future__ import annotations

import re

_RESULT_PHRASE = re.compile(
    r"\b(?:(?:our|the|these|experimental)\s+(?:results|experiments|findings|evaluation|analysis)\s+"
    r"(?:show|shows|showed|demonstrate|demonstrates|demonstrated|confirm|confirms|confirmed|indicate|indicates|"
    r"reveal|reveals|suggest|suggests|prove|proves|establish|establishes)"
    r"|we\s+(?:show|showed|demonstrate|demonstrated|confirm|confirmed|find|found|prove|proved|establish|observe|observed)"
    r"|(?:is|are|was|were)\s+(?:shown|demonstrated|confirmed|found|proven)\s+to"
    r"|this\s+(?:confirms|demonstrates|shows|proves))\b",
    re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|fail|fails|failed|contrary|refute|refutes|refuted|"
                       r"unable|cannot|inconclusive|only partially)\b|n't\b", re.IGNORECASE)
_STOP = {"that", "than", "those", "these", "this", "with", "from", "also", "into", "over", "more", "less", "their",
         "which", "when", "will", "would", "such", "than", "both", "each", "only", "solely", "using", "based", "yield",
         "yields", "better", "worse", "improve", "improves", "outperform", "outperforms", "performance"}
_SENTENCE = re.compile(r"((?<=[.!?])\s+(?=[A-Z\\]))")
MIN_OVERLAP = 0.6


def _content(text: str) -> set[str]:
    """Content-word stems (first 6 letters, so 'networks' ~ 'network')."""
    return {w[:6] for w in re.findall(r"[a-z][a-z\-]{3,}", text.lower()) if w not in _STOP}


def _tex(s: str) -> str:
    return re.sub(r"(?<!\\)([_%&#$])", r"\\\1", s)


def verdict_sentence(hypothesis: str, verdict: str, detail: str = "") -> str:
    h = hypothesis.strip().rstrip(".")
    h = _tex(h[:1].lower() + h[1:]) if h else "the proposed method improves on the baseline"
    detail = f" ({_tex(detail)})" if detail else ""
    return {
        "not_supported": f"The experiment does not support the hypothesis that {h}{detail}.",
        "inconclusive": f"The experiment did not distinguish the methods, so it neither supports nor refutes the "
                        f"hypothesis that {h}{detail}.",
        "mixed": f"The experiment supports the hypothesis that {h} only partially{detail}.",
        "not_significant": f"The proposed method was better on average, but not significantly, so the experiment does "
                           f"not establish the hypothesis that {h}{detail}.",
        "untested": f"The hypothesis that {h} remains untested, because the experiment produced no results.",
    }[verdict]


def restates_hypothesis(sentence: str, hypothesis_words: set[str]) -> bool:
    if not hypothesis_words or not _RESULT_PHRASE.search(sentence) or _NEGATION.search(sentence):
        return False
    return len(hypothesis_words & _content(sentence)) / len(hypothesis_words) >= MIN_OVERLAP


def fix_hypothesis_claims(paper: dict, hypothesis: str, verdict: str, detail: str = "") -> list[dict]:
    """Replace, in the abstract and every section, sentences that present the hypothesis as a result, unless the
    verdict is "supported". Changes ``paper`` in place; returns [{"section", "original", "replacement"}]."""
    words = _content(hypothesis or "")
    if verdict == "supported" or len(words) < 4:
        return []
    replacement = verdict_sentence(hypothesis, verdict, detail)
    fixes: list[dict] = []

    def fix(text: str, where: str) -> str:
        if not isinstance(text, str) or not text:
            return text
        parts = _SENTENCE.split(text)  # sentences at even indices, the original whitespace between them at odd ones
        changed = False
        for i in range(0, len(parts), 2):
            if restates_hypothesis(parts[i], words):
                fixes.append({"section": where, "original": parts[i].strip(), "replacement": replacement})
                parts[i] = replacement
                changed = True
        return "".join(parts) if changed else text

    paper["abstract"] = fix(paper.get("abstract", ""), "abstract")
    for name, text in list((paper.get("sections") or {}).items()):
        paper["sections"][name] = fix(text, name)
    return fixes
