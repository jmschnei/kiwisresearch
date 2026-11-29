"""Tests for paper generation."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.papers.latex_templates import PaperTemplate, ConferenceFormat
from kiwis.papers.formatter import format_results_table


def test_conference_format_preamble():
    fmt = ConferenceFormat(conference_name="NeurIPS", year=2024)
    preamble = fmt.get_preamble()
    assert "\\documentclass" in preamble
    assert "article" in preamble


def test_paper_template_render():
    template = PaperTemplate(
        title="My Cool Research",
        authors=["Alice", "Bob"],
        abstract="We propose a novel method.",
        sections={
            "introduction": "Introduction text here.",
            "methodology": "Method described.",
            "results": "Results show improvement.",
        },
    )
    
    latex = template.render()
    assert "\\documentclass" in latex
    assert "My Cool Research" in latex
    assert "Alice" in latex
    assert "\\section{Introduction}" in latex


def test_results_table_formatting():
    methods = ["Our Method", "Baseline A", "Baseline B"]
    metrics = {
        "accuracy": [0.95, 0.87, 0.82],
        "f1_score": [0.93, 0.85, 0.79],
    }
    
    table = format_results_table(methods, metrics)
    assert "\\begin{table}" in table
    assert "\\toprule" in table
    assert "Our Method" in table


def test_prose_specials_are_escaped_but_not_latex():
    """Real papers did not compile: "the SST2_Subset dataset", "pos_label=1" in prose (Missing $ inserted)."""
    from kiwis.papers.latex_text import escape_prose
    assert escape_prose("on the SST2_Subset dataset, 95% & more #1") == r"on the SST2\_Subset dataset, 95\% \& more \#1"
    kept = (r"Already \_ ok, $x_i$ and \(a_b\), \cite{smith_2020}, \ref{tab:a_b}, \url{http://x/a_b}"
            "\n\\begin{tabular}{ll}a & b_c \\\\\\end{tabular}\n\\begin{align}x_1 &= 2\\end{align}")
    assert escape_prose(kept) == kept
    assert escape_prose("") == ""


def test_writer_latex_compiles_identifiers_in_prose():
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.orchestrator.pipeline import PipelineState
    tex = WriterAgent()._generate_latex({"title": "On adult_income_p", "abstract": "pos_label=1 failed",
                                         "sections": {"results": "MAE $y_i$ on SST2_Subset"}}, PipelineState())
    assert r"On adult\_income\_p" in tex and r"pos\_label=1" in tex and r"MAE $y_i$ on SST2\_Subset" in tex
