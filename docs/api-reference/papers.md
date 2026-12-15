# 📄 Papers API Reference

Package `kiwis.papers`: the checks that keep the paper consistent with the experiment and the literature, plus LaTeX
helpers. The writer and the reviewer call them; none of them trusts what a model wrote.

| Module | Guarantees |
|--------|------------|
| `references.py` | Only papers actually retrieved are cited; the bibliography is generated, never written by a model |
| `citation_verifier.py` | Each cited paper's abstract is checked against the sentence citing it (advisory) |
| `hypothesis_check.py` | The paper does not present the hypothesis as a finding when the computed verdict does not support it |
| `dataset_check.py` | The paper names the dataset the experiment really used |
| `latex_text.py` | Model prose does not break the LaTeX build |
| `latex_templates.py`, `formatter.py` | Generic templates and table helpers (not used by the pipeline) |

---

## `references.py`

The librarian's retrieved papers (arXiv, Semantic Scholar, the vector store) become a reference list with stable
citation keys (`<lastname><year><titleword>`, e.g. `smith2020graph`). Only the **existence** and metadata of a
reference are guaranteed here; whether it supports the claim is checked by `citation_verifier`.

| Function | Description |
|----------|-------------|
| `build_references(papers, limit=40)` | Normalize, deduplicate by title (merging missing metadata), cap and assign unique keys |
| `extract_citations(text)` | Keys cited with `\cite{…}` (any variant) or `[key]` |
| `check_citations(paper, references)` | Returns `(paper, report)`: bracket citations of real keys become `\cite`, unknown keys are removed from the abstract, sections and table captions. `report`: `cited`, `unknown`, `uncited`, `total`, `repairs` (`section`, `original`, `cleaned`, `removed`) |
| `apply_repairs(paper, rewrites, repairs, references)` | Put model rewrites of the sentences that lost a citation back into the paper (only if they cite nothing unknown) |
| `format_reference(ref, escape=False)`, `bibliography_items(refs, cited)` | Bibliography for the LaTeX document |
| `to_bibtex(ref)`, `bibtex_file(refs)` | `references.bib` |
| `latex_escape(text)` | Escape LaTeX special characters |

## `citation_verifier.py`

An LLM acts as an independent judge: for each (sentence, cited reference) pair it reads the reference's title and
abstract and answers `supported`, `partial`, `unsupported` or `unverifiable` (details only in the full text). The
verdicts are advisory: the reviewer sees the problems and can ask for changes.

| Function | Description |
|----------|-------------|
| `extract_claims(paper, references)` | One claim per (sentence, known cited key) |
| `await verify_claims(claims, references, judge, cache=None, max_claims=30)` | Judge in batches of 8; `judge(system, user) -> str`; the cache skips unchanged claims in later review rounds. Returns `{checked, supported, partial, unsupported, unverifiable, items}` |
| `format_problems(verification, limit=8)` | The unsupported / partial claims as text for the reviewer |

## `hypothesis_check.py`

Small writer models restate the hypothesis as a result ("Our results show that X …") even when told the results
contradict it. Sentences with a result phrase, at least 60 % of the hypothesis' content words and no negation are
replaced with a fixed sentence stating the computed verdict.

`fix_hypothesis_claims(paper, hypothesis, verdict, detail="") -> list[dict]` (the replacements: `section`,
`original`, `replacement`), `restates_hypothesis(sentence, words)`, `verdict_sentence(hypothesis, verdict, detail)`.

## `dataset_check.py`

Hypotheses end with "… on &lt;dataset&gt;", and small models invent or guess the dataset ("Molecular Projections
dataset"); the engineer then uses a real, verified one (ESOL), and the writer would copy the wrong name.

| Function | Description |
|----------|-------------|
| `hypothesis_dataset(hypothesis)` | The dataset named after "on" (generic phrases such as "unseen datasets" are ignored) |
| `used_dataset(results)` | Short name of the data actually used: the search name of the verified candidate it loaded ("ESOL"), else the `DATA_SOURCE` text without URLs; `"synthetic data"`; `None` if unknown |
| `used_candidate(results)` | The verified candidate the experiment loaded, matched by OpenML id, repository name or (if unique) exact name — never by substring |
| `dataset_mismatch(hypothesis, results)` | `(named, used)` when they differ |
| `mismatch_note(hypothesis, results)` | Instruction for the writer |
| `fix_dataset_mentions(paper, hypothesis, results)` | Replace the wrong name in the sections that describe this experiment (abstract, method, experiments, results, …); returns `{section, replaced, with, count}` per section |
| `dataset_facts(results)` | `{name, url, rows, columns, used_rows, label, splits}` of the data used: name and URL of the verified candidate it loaded (so a wrong repository in the script's `DATA_SOURCE` label does not reach the paper), size from the printed `shape` (a shape smaller than the candidate is the subset the run used, `used_rows`), splits from lines such as `Train set size: 16000`; `{}` for synthetic or unknown data |
| `facts_note(results)` | The facts as a prompt block for the writer and the reviewer |
| `fix_dataset_facts(paper, results)` | In the abstract and the experiment sections: replace names of verified datasets the run did not load, and sentences stating a dataset size (rows, samples, transactions, features, columns…) that is not within 1% of a measured one, with the measured sizes; class-specific counts ("492 fraudulent transactions") are not checked. Returns `{section, replaced, with, count}` |

## `method_check.py`

Plans name models the sandbox does not have (LightGBM, XGBoost, deep networks); the engineer implements the closest
available equivalent, but the writer would describe the plan.

| Function | Description |
|----------|-------------|
| `code_models(code)` | scikit-learn estimators the script instantiates, plus the classes it defines |
| `models_note(code)` | Prompt line for the writer and the reviewer |
| `method_mismatches(paper, code)` | Model families (`FAMILIES`) named in the abstract or the method/experiment/results sections that the code never uses: `{family, section, sentence}`. Sentences with a citation, about other work ("recent studies have proposed …") or saying the model was replaced or not available are skipped |
| `mismatch_facts(mismatches)` | The mismatches as ground truth for the reviewer |

## `latex_text.py`

`escape_prose(text)` escapes `_`, `%`, `&`, `#` in prose (a bare `_` breaks the whole PDF, `%` silently comments out
the rest of the line) but not inside math, identifier arguments (`\cite`, `\label`, `\ref`, `\url`, `\href`) or
environments where they have a meaning (tables, aligned equations).

## `latex_templates.py` and `formatter.py`

Generic helpers kept for custom use; the writer builds its own document and results table.

- `ConferenceFormat(conference_name="NeurIPS", year=2024, font_size=10, margin_inch=1.0)` — `get_preamble()`,
  `get_conf_specific()`.
- `PaperTemplate(title, authors, affiliations, abstract, sections, bibliography_entries, tables, figures)` — renders
  a complete LaTeX document.
- `format_results_table(methods, metrics, metric_names=None)`, `format_ablation_table(methods, results_dict)` —
  booktabs tables.
