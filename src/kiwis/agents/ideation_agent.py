"""Ideation and Hypothesis Generation Agent.

Analyzes literature gaps and proposes novel, viable research questions.
"""

from __future__ import annotations

import re

from .base import AgentContext, AgentOutput, AgentState, BaseAgent
from ..models.defaults import DEFAULT_MODEL
from .parsing import extract_json


class IdeationAgent(BaseAgent):
    ROLE = "ideation"
    DESCRIPTION = (
        "You propose novel, well-motivated research hypotheses by identifying gaps in the "
        "current literature. Each hypothesis must be: (1) grounded in existing work, "
        "(2) technically feasible with available datasets/methods, and (3) potentially impactful."
    )

    SYSTEM_PROMPT = """You are the Ideation Agent for a scientific research automation system.

Your task is to analyze gaps in the literature and propose concrete, testable hypotheses.

Every hypothesis must be ONE comparison that a single experiment can confirm or refute:
"<proposed method> achieves better <metric> than <baseline> on <dataset or task>".
  Example of the FORM only (another field; do not copy it): "Label smoothing gives higher top-1 accuracy than plain
  cross-entropy for a ResNet-18 on CIFAR-10."
  Bad (not testable as a comparison): "Models with different embeddings exhibit varying performance", "We explore
  whether attention helps", "Attention can be useful".
Write hypotheses about the research domain below, with methods, baselines and datasets from that domain.
The dataset must be a well-known public dataset of EXACTLY the task in the research domain, with its labels or
targets: for fraud detection a dataset labelled fraud / not fraud, not a dataset of a neighbouring task (credit
risk, loan default); for network intrusion detection labelled network traffic, not generic anomaly data.
The baseline must be a concrete, standard method, and the metric a standard one that fits the task: accuracy, F1
or ROC-AUC when the model predicts a class or label (classification, detection, recognition, sentiment, fraud...);
MAE or RMSE only when it predicts a number (regression, forecasting).
The experiment will run in a few minutes on a CPU with ONLY numpy, pandas, scipy and scikit-learn (no PyTorch,
TensorFlow, XGBoost, LightGBM or pre-trained models). Both methods must be implementable with these, e.g. an
MLPClassifier instead of a CNN or LSTM, HistGradientBoosting instead of XGBoost, TF-IDF features instead of embeddings.

For each hypothesis you generate, include:
1. **Title**: Clear, specific title (10-20 words)
2. **Hypothesis**: the one-sentence comparison above
3. **proposed_method, baseline, metric, dataset**: the four parts of the comparison
4. **Motivation**: Why this gap matters (cite prior work)
5. **Feasibility**: What datasets/methods make it testable
6. **Novelty**: How it differs from existing approaches
7. **Risk Level**: Low / Medium / High

Respond in structured JSON format:
```json
{
  "hypotheses": [
    {
      "title": "...",
      "hypothesis": "<proposed method> achieves better <metric> than <baseline> on <dataset>",
      "proposed_method": "...",
      "baseline": "...",
      "metric": "...",
      "dataset": "...",
      "motivation": "...",
      "feasibility": "...",
      "novelty": "...",
      "risk_level": "Low"
    }
  ],
  "top_hypothesis_index": 0,
  "rationale": "Why this hypothesis was selected"
}
```"""

    def __init__(self, llm_provider=None, model_config=None, dataset_finder=None, dataset_namer=None):
        super().__init__("ideation-agent")
        self._llm = llm_provider
        self._model_config = model_config
        # async (plan, topic, hypothesis) -> [DatasetCandidate]; only with internet access (see the engineer)
        self._dataset_finder = dataset_finder
        # async (topic) -> [dataset name]; default: ask this agent's own model (see suggest_dataset_names)
        self._dataset_namer = dataset_namer

    async def execute(self, context: AgentContext) -> AgentOutput:
        self.state = AgentState.RUNNING
        
        # Build prompt from available context
        lit_summary = context.literature_review.get("summary", "No literature review yet.")
        current_knowledge = context.research_topic

        prompt = f"""Research Domain: {current_knowledge}

Current Literature Summary:
{lit_summary}

Identify research gaps and propose hypotheses. Generate 3-5 novel hypotheses."""
        known = await self._known_datasets(context)
        if known:
            prompt += ("\n\nPublic datasets found for this domain (they exist and load). Prefer one of them as the dataset "
                       "if it is about exactly this task; ignore those that are not:\n" + known)

        if self._llm:
            from ..models.base import ChatMessage, ModelConfig
            config = self._model_config or ModelConfig(model_name=DEFAULT_MODEL, temperature=0.7)
            msgs = [
                ChatMessage(role="system", content=self.SYSTEM_PROMPT),
                ChatMessage(role="user", content=prompt),
            ]
            from .parsing import chat_json
            response_text, parsed = await chat_json(self._llm, msgs, config, required=("hypotheses",))
        else:
            parsed = None
            response_text = "# Placeholder: LLM not configured\n# Hypothesis generation requires an active LLM provider."
        
        # Parse output
        import json
        import re
        
        try:
            # Extract JSON from markdown code blocks
            data = parsed if parsed is not None else extract_json(response_text)
            if not data or not isinstance(data.get("hypotheses"), list) or not data["hypotheses"]:
                data = {"hypotheses": [{"title": "N/A", "hypothesis": _hypothesis_from_text(response_text), "motivation": "",
                                        "feasibility": "", "novelty": "", "risk_level": "Medium"}],
                        "top_hypothesis_index": 0, "rationale": ""}
        except (json.JSONDecodeError, Exception):
            data = {
                "hypotheses": [{"title": "Generated from text", "hypothesis": response_text, "motivation": "", "feasibility": "", "novelty": "", "risk_level": "Medium"}],
                "top_hypothesis_index": 0,
                "rationale": "Extracted from LLM output"
            }

        # Update context with the top hypothesis, in the testable "A beats B on M" form
        hypotheses = [h for h in data.get("hypotheses", []) if isinstance(h, dict)]
        form = "none"
        if hypotheses:
            idx = data.get("top_hypothesis_index", 0)
            # small models sometimes return an out-of-range or non-integer index
            top = hypotheses[idx] if isinstance(idx, int) and 0 <= idx < len(hypotheses) else hypotheses[0]
            context.hypothesis, form = await self._comparative(top, hypotheses, context)
            context.hypothesis = fit_metric(context.hypothesis, context.research_topic)

        self.state = AgentState.COMPLETED
        self.output = AgentOutput(
            agent_name=self.name,
            state=AgentState.COMPLETED,
            data={"hypotheses": data.get("hypotheses", []), "rationale": data.get("rationale", ""),
                  "selected_hypothesis": context.hypothesis, "hypothesis_form": form},
            metadata={"model": getattr(self._model_config, 'model_name', 'unknown') if self._model_config else 'n/a'},
        )
        return self.output

    async def _known_datasets(self, context: AgentContext) -> str:
        """Verified public datasets found from the topic alone, one line each; "" without internet access, without a
        finder or when nothing is found. Without them the model names a dataset from memory, and named German Credit
        (credit risk) for a credit-card fraud topic although OpenML has the fraud data."""
        if not self._dataset_finder:
            return ""
        from .engineer_agent import suggest_dataset_names
        topic = context.research_topic or ""
        # the topic alone finds whatever shares its words ("anomaly detection" -> a synthetic time series for an
        # intrusion topic); the names a model knows for the task (KDDCup99, NSL-KDD) are searched first
        names = await (self._dataset_namer(topic) if self._dataset_namer
                       else suggest_dataset_names(self._llm, self._model_config, topic))
        try:
            candidates = await self._dataset_finder({}, topic, "", names=names)
        except Exception:  # noqa: BLE001 - optional: ideation works without it
            return ""
        context.execution_results["ideation_dataset_search_names"] = names
        context.execution_results["ideation_dataset_candidates"] = [c.name for c in candidates]
        return "\n".join(f"- {c.name}" + (f": target column {c.target}" if c.target else "")
                         + (f", {c.rows} rows" if c.rows else "") for c in candidates)

    REFORMULATE_PROMPT = """Rewrite this research hypothesis as ONE comparison that a single experiment can confirm or
refute: "<proposed method> achieves better <metric> than <baseline> on <dataset or task>". Keep its idea; pick a
concrete standard baseline and metric if it names none (accuracy, F1 or ROC-AUC for a class or label; MAE or RMSE
for a number).

Research domain: {topic}
Hypothesis: {hypothesis}

Reply with ONLY {{"hypothesis": "...", "proposed_method": "...", "baseline": "...", "metric": "...", "dataset": "..."}}"""

    async def _comparative(self, top: dict, hypotheses: list[dict], context: AgentContext) -> tuple[str, str]:
        """(hypothesis text, how it was obtained). A hypothesis must compare a proposed method with a baseline, or no
        experiment can confirm it and the computed verdict (proposed vs. best baseline) does not apply. Order: the
        top one if comparative, another comparative one from the list, one built from the top's structured fields,
        a reformulation by the model; else the top one unchanged ("not_comparative")."""
        text = str(top.get("hypothesis") or "").strip()
        if is_comparative(text):
            return text, "comparative"
        for h in hypotheses:
            if is_comparative(str(h.get("hypothesis") or "")):
                return str(h["hypothesis"]).strip(), "comparative_alternative"
        built = from_parts(top)
        if built:
            return built, "built_from_fields"
        if self._llm and text:
            from ..models.base import ChatMessage, ModelConfig
            from .parsing import chat_json
            config = self._model_config or ModelConfig(model_name=DEFAULT_MODEL, temperature=0.3)
            prompt = self.REFORMULATE_PROMPT.format(topic=context.research_topic, hypothesis=text)
            try:
                _, data = await chat_json(self._llm, [ChatMessage(role="user", content=prompt)], config,
                                          required=("hypothesis",))
            except Exception:  # noqa: BLE001 - keep the original hypothesis
                data = None
            if isinstance(data, dict):
                new = str(data.get("hypothesis") or "").strip()
                if is_comparative(new):
                    return new, "reformulated"
                built = from_parts(data)
                if built:
                    return built, "reformulated"
        return text, "not_comparative"


_COMPARISON = re.compile(r"\b(?:than|outperform(?:s|ed)?|surpass(?:es)?|compared\s+(?:to|with)|relative\s+to|"
                         r"versus|vs\.?|over\s+(?:a|an|the)\b)", re.IGNORECASE)
_VAGUE = re.compile(r"\b(?:varying|vary|varies|explore|explores|investigate|investigates|examine|study|studies|"
                    r"different\s+\w+\s+(?:exhibit|show|have))\b", re.IGNORECASE)


def is_comparative(hypothesis: str) -> bool:
    """A testable comparison ("A achieves lower MAE than B") rather than a vague claim ("... varying performance")."""
    return bool(hypothesis and len(hypothesis) >= 20 and _COMPARISON.search(hypothesis) and not _VAGUE.search(hypothesis))


_CLASSIFICATION = re.compile(r"classif|detect|recogni|sentiment|fraud|spam|intrusion|churn|diagnos|digit|"
                             r"\bclass(?:es)?\b|\blabels?\b", re.IGNORECASE)
_REGRESSION = re.compile(r"forecast|regress", re.IGNORECASE)
_ERROR_METRIC = re.compile(r"\b(?:lower|better|higher|smaller|reduced)\s+(?:"
                           r"(?:mean\s+absolute|root\s+mean\s+squared?|mean\s+squared?)\s+error(?:\s*\((?:MAE|RMSE|MSE)\))?"
                           r"|(?:MAE|RMSE|MSE)\b)", re.IGNORECASE)


def fit_metric(hypothesis: str, topic: str = "") -> str:
    """The hypothesis with an error metric (MAE, RMSE, MSE) replaced by accuracy when the task is a classification:
    small models copy "MAE" into hypotheses about digits or fraud, and the experiment then cannot measure it."""
    text = f"{topic} {hypothesis}"
    if not _CLASSIFICATION.search(text) or _REGRESSION.search(text):
        return hypothesis
    return _ERROR_METRIC.sub("higher accuracy", hypothesis)


def from_parts(h: dict) -> str:
    """The comparison built from structured fields, if the proposed method and the baseline are both given."""
    parts = {k: str(h.get(k) or "").strip().rstrip(".") for k in ("proposed_method", "baseline", "metric", "dataset")}
    if not parts["proposed_method"] or not parts["baseline"] or parts["proposed_method"].lower() == parts["baseline"].lower():
        return ""
    metric = f"better {parts['metric']}" if parts["metric"] else "better performance"
    dataset = f" on {parts['dataset']}" if parts["dataset"] else ""
    return f"{parts['proposed_method'][:1].upper()}{parts['proposed_method'][1:]} achieves {metric} than {parts['baseline']}{dataset}."


def _hypothesis_from_text(text: str) -> str:
    """Best effort when the reply is not parseable JSON: the first "hypothesis" value, else the first prose line."""
    import re
    match = re.search(r'"hypothesis"\s*:\s*"((?:[^"\\]|\\.)+)"', text or "")
    if match:
        return match.group(1).strip()
    for line in re.sub(r"```.*?```", "", text or "", flags=re.DOTALL).splitlines():
        line = line.strip(" #*-")
        if len(line) > 20:
            return line[:500]
    return (text or "").strip()[:500]
