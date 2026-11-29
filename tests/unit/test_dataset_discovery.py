"""Dataset discovery: catalogue search, verification and how the engineer and reviewer use the results (no network)."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.execution.dataset_discovery import (DatasetFinder, csv_header, format_candidates, openml_matches,
                                               search_terms, search_tiers)
from kiwis.models.base import ChatMessage, ModelConfig


def _entry(did, name, rows=1000, version=1):
    return {"did": did, "name": name, "version": version, "file_id": did * 100,
            "quality": [{"name": "NumberOfInstances", "value": f"{rows}.0"}]}


CATALOGUE = [_entry(1, "isolet"), _entry(2, "esol"), _entry(3, "esol", version=2), _entry(4, "BNG(esol)"),
             _entry(5, "AqSolDB-solubility"), _entry(6, "huge-esol-extended", rows=5_000_000), _entry(7, "creditcard")]


def test_search_terms_plan_names_first_then_topic():
    plan = {"datasets": [{"name": "ESOL (Delaney) dataset"}, "Lipophilicity"]}
    terms = search_terms(plan, "graph neural networks for aqueous solubility")
    assert terms[:3] == ["ESOL", "Delaney", "Lipophilicity"]
    assert "aqueous solubility" in terms and "solubility" in terms
    assert not {"graph neural", "networks", "for"} & set(terms)  # generic words are not dataset names
    assert search_terms({}, "credit card fraud")[0] == "credit card"


def test_single_keywords_are_not_searched():
    primary, fallback = search_tiers({"datasets": [{"name": "Molecular Property Prediction Dataset"}]},
                                     "graph neural networks for molecular property prediction", names=["ESOL"])
    assert primary[:2] == ["ESOL", "Molecular Property Prediction"] and "graph" not in primary
    assert "graph" in fallback and "ESOL" not in fallback

    searched = []

    async def get(url, max_bytes=None):
        searched.append(url)
        if "data/list" in url:
            return json.dumps({"data": {"dataset": [_entry(9, "graph-inference")]}}).encode()
        if "data/features/9" in url:
            return json.dumps({"data_features": {"feature": [{"name": "x"}]}}).encode()
        if "data/get_csv/900" in url:
            return b"x\n1\n"
        if "api/datasets?search=" in url:
            return b"[]"
        raise AssertionError(url)

    found = asyncio.run(DatasetFinder(get=get)({}, "graph mining", names=["ESOL"]))
    assert found == []  # nothing for the names: no unrelated "graph" dataset as a stand-in
    assert asyncio.run(DatasetFinder(get=get)({}, "graph mining", names=["graph-inference"]))[0].matched == "graph-inference"


def test_code_fence_with_text_after_language():
    from kiwis.agents.parsing import extract_code
    assert extract_code("```python code block\nimport numpy\n```") == "import numpy\n"
    assert extract_code("```python script\nprint(1)") == "print(1)"  # unterminated


def test_openml_matches_skip_generated_huge_and_later_versions():
    found = openml_matches(CATALOGUE, ["ESOL", "solubility", "credit card"])
    assert [(e["did"], e["_matched"]) for e in found] == [(2, "ESOL"), (7, "credit card"), (5, "solubility")]


def test_csv_header():
    assert csv_header(b"smiles,measured log solubility\nCCO,-0.77\n", "esol.csv") == ["smiles", "measured log solubility"]
    assert csv_header(b"a\tb\n1\t2\n", "x.tsv") == ["a", "b"]
    assert csv_header(b"only,a,header", "x.csv") == []  # no data rows: not usable


def _fake_web(fail_hf_file=False):
    urls = []

    async def get(url, max_bytes=None):
        urls.append(url)
        if "data/list" in url:
            return json.dumps({"data": {"dataset": CATALOGUE}}).encode()
        if "data/features/2" in url:
            return json.dumps({"data_features": {"feature": [
                {"name": "smiles"}, {"name": "logS", "is_target": "true"}, {"name": "row", "is_row_identifier": "true"}]}}).encode()
        if "data/features" in url:
            raise RuntimeError("HTTP 404")  # unverifiable -> dropped
        if "data/get_csv/200" in url:  # OpenML's CSV export of dataset 2: the columns as loaded
            assert max_bytes
            return b"smiles,logS,row\nCCO,-0.77,1\n"
        if "api/datasets?search=" in url:
            return json.dumps([{"id": "lab/esol"}, {"id": "lab/gated", "gated": "auto"}]).encode()
        if "api/datasets/lab/esol" in url:
            return json.dumps({"siblings": [{"rfilename": "test.csv", "size": 900}, {"rfilename": "train.csv", "size": 9000},
                                            {"rfilename": "big.csv", "size": 10**9}, {"rfilename": "README.md"}],
                               "cardData": {"license": "mit"}}).encode()
        if url.endswith("train.csv"):
            if fail_hf_file:
                raise RuntimeError("HTTP 404")
            assert max_bytes  # only the first bytes are downloaded
            return b"smiles,logS\nCCO,-0.77\n"
        raise AssertionError(f"unexpected url {url}")

    return get, urls


def test_finder_returns_only_verified_candidates():
    get, urls = _fake_web()
    found = asyncio.run(DatasetFinder(get=get)({"datasets": [{"name": "ESOL"}]}, "aqueous solubility"))
    assert [c.source for c in found] == ["openml", "huggingface"]
    openml, hf = found
    assert openml.load.endswith('pd.read_csv("https://www.openml.org/data/get_csv/200", na_values=["?"])  # missing values are "?"')
    assert openml.columns == ["smiles", "logS", "row"] and openml.target == "logS" and "fetch_openml" not in openml.load
    assert hf.url.endswith("/lab/esol/resolve/main/train.csv") and hf.columns == ["smiles", "logS"]
    assert "license: mit" in hf.note and "test.csv" in hf.note and "big.csv" not in hf.note
    assert not any("gated" in u for u in urls)
    text = format_candidates(found)
    assert "VERIFIED DATASETS" in text and "data/get_csv/200" in text and 'pd.read_csv("https://' in text

    get, _ = _fake_web(fail_hf_file=True)
    found = asyncio.run(DatasetFinder(get=get)({"datasets": [{"name": "ESOL"}]}))
    assert [c.source for c in found] == ["openml"]


def test_finder_survives_network_failure():
    async def down(url, max_bytes=None):
        raise RuntimeError("Name or service not known")
    assert asyncio.run(DatasetFinder(get=down)({}, "solubility")) == []
    assert format_candidates([]) == ""


class _Net:
    network_enabled = True

    def __init__(self, stdout):
        self.stdout, self.runs = stdout, 0

    async def execute_python(self, code, filename="experiment.py"):
        from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
        self.runs += 1
        seeds = "".join(f'SEED_RESULTS: {{"seed": {i}, "mae": {0.5 + i / 100}}}\n' for i in range(3))
        return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=self.stdout + seeds)


class _Coder:
    """Writes code; answers the dataset-name question (its own system prompt) with JSON."""

    def __init__(self):
        self.prompts, self.suggest_calls = [], 0

    async def chat(self, messages, config):
        if messages[0].content.startswith("You name public benchmark datasets"):
            self.suggest_calls += 1
            return ChatMessage("assistant", '{"datasets": ["ESOL", "FreeSolv", "https://x"]}')
        self.prompts.append(messages[-1].content)
        return ChatMessage("assistant", "```python\nprint(1)\n```")


def _engineer(llm, sandbox, finder):
    from kiwis.agents.engineer_agent import EngineerAgent
    return EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=sandbox, dataset_finder=finder)


def test_engineer_gets_verified_datasets_when_online():
    from kiwis.execution.dataset_discovery import DatasetCandidate
    from kiwis.orchestrator.pipeline import PipelineState
    calls = []

    async def finder(plan, topic, hypothesis, names=()):
        calls.append((topic, hypothesis, names))
        return [DatasetCandidate(source="openml", name="esol (OpenML id 2)", load="df = fetch_openml(data_id=2).frame",
                                 columns=["smiles", "logS"], rows=1128, url="https://www.openml.org/d/2")]

    llm, sandbox = _Coder(), _Net("DATA_SOURCE: synthetic\nmae: 0.5\n")
    state = PipelineState(research_topic="solubility", hypothesis="H")
    asyncio.run(_engineer(llm, sandbox, finder).execute(state))
    assert calls == [("solubility", "H", ["ESOL", "FreeSolv"])]  # URLs are not names
    assert state.execution_results["dataset_search_names"] == ["ESOL", "FreeSolv"]
    assert "VERIFIED DATASETS" in llm.prompts[0] and "fetch_openml(data_id=2)" in llm.prompts[0]
    assert "verified real datasets" in llm.prompts[1] and "VERIFIED DATASETS" in llm.prompts[1]  # nudge keeps the list
    assert state.execution_results["dataset_candidates"][0]["rows"] == 1128

    offline, llm = _Net("DATA_SOURCE: synthetic\nmae: 0.5\n"), _Coder()
    offline.network_enabled = False
    calls.clear()
    asyncio.run(_engineer(llm, offline, finder).execute(PipelineState(research_topic="t")))
    assert calls == [] and llm.suggest_calls == 0 and "VERIFIED" not in llm.prompts[0]


def test_engineer_runs_when_discovery_fails():
    from kiwis.orchestrator.pipeline import PipelineState

    async def broken(plan, topic, hypothesis, names=()):
        raise RuntimeError("boom")

    llm, sandbox = _Coder(), _Net("DATA_SOURCE: https://x\nmae: 0.5\n")
    out = asyncio.run(_engineer(llm, sandbox, broken).execute(PipelineState(research_topic="t")))
    assert out.data["experiment_status"] == "success" and "VERIFIED" not in llm.prompts[0]


def test_factory_wires_discovery_only_with_network(tmp_path):
    from kiwis.config.settings import Settings
    from kiwis.orchestrator.agent_factory import AgentFactory
    s = Settings.default()
    assert AgentFactory(s).create("engineer")._dataset_finder is None  # network isolated by default
    s.sandbox.network_isolated = False
    assert AgentFactory(s).create("engineer")._dataset_finder is not None
    s.sandbox.dataset_discovery = False
    assert AgentFactory(s).create("engineer")._dataset_finder is None


def test_reviewer_format_example_is_json_and_verdict_is_required():
    import re
    from kiwis.agents.reviewer_agent import ReviewerAgent
    from kiwis.orchestrator.pipeline import PipelineState

    example = re.search(r"```json\n(.*?)```", ReviewerAgent.SYSTEM_PROMPT, re.DOTALL).group(1)
    example = re.sub(r",\s*\.\.\.", "", example)  # the "..." placeholders
    assert isinstance(json.loads(example)["required_changes"][0], dict)

    class TwoStep:
        def __init__(self):
            self.calls = 0

        async def chat(self, messages, config):
            self.calls += 1
            reply = '{"strengths": ["s"]}' if self.calls == 1 else '{"overall_verdict": "Reject", "weaknesses": []}'
            return ChatMessage("assistant", reply)

    llm, state = TwoStep(), PipelineState(research_topic="t")
    out = asyncio.run(ReviewerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m")).execute(state))
    assert llm.calls == 2 and out.data["verdict"] == "Reject"


def test_csv_sample_needs_a_numeric_column():
    from kiwis.execution.dataset_discovery import csv_sample
    cols, numeric = csv_sample(b"SMILES,Question,Answer\nCCO,What is it?,Ethanol\nC,Name?,Methane\n", "qa.csv")
    assert cols == ["SMILES", "Question", "Answer"] and numeric == []
    cols, numeric = csv_sample(b"smiles,logS,note\nCCO,-0.77,a\nC,1e-3,\nCCC,-1.2,b\nCC", "esol.csv")  # last line cut
    assert numeric == ["logS"]


def test_hub_hits_must_match_the_dataset_name_not_the_author():
    async def get(url, max_bytes=None):
        if "data/list" in url:
            return json.dumps({"data": {"dataset": []}}).encode()
        if "api/datasets?search=" in url:
            return json.dumps([{"id": "Davis/Swahili-tweet-sentiment"}, {"id": "lab/davis"}]).encode()
        if "api/datasets/lab/davis" in url:
            return json.dumps({"siblings": [{"rfilename": "davis.csv", "size": 900}]}).encode()
        if url.endswith("davis.csv"):
            return b"drug,target,affinity\nD1,T1,5.0\n"
        raise AssertionError(f"unexpected url {url}")

    found = asyncio.run(DatasetFinder(get=get)({}, names=["davis"]))
    assert [c.name for c in found] == ["lab/davis (davis.csv)"]


def test_headerless_files_are_rejected():
    """A real SST-2 TSV has no header: its first row (label, a printed array, a sentence) became the column names."""
    from kiwis.execution.dataset_discovery import headerless
    assert headerless(["1", "[4.4510115e-04 9.9955493e-01]", "tways smartly through heroines' transcendent stages"])
    assert not headerless(["reviewerName", "overall", "reviewText", "Unnamed: 0", "2019 value"])


def test_long_column_lists_show_the_tail_and_the_label():
    """KDD Cup 1999 has 43 columns, the label ("target", "attack_type") last; with only the first 30 shown the script
    guessed df['label'], got a KeyError and fell back to synthetic data."""
    from kiwis.execution.dataset_discovery import DatasetCandidate, label_columns
    cols = [f"f{i}" for i in range(41)] + ["target", "attack_type"]
    block = format_candidates([DatasetCandidate(source="huggingface", name="Pakapak/kdd_cup_1999 (kdd_df.csv)",
                                                load="df = pd.read_csv(u)", columns=cols, url="u")])
    assert "target, attack_type" in block and "likely label column(s): target, attack_type" in block
    assert "f0," in block and "(13 more)" in block
    assert label_columns(["Class", "x", "income"]) == ["Class", "income"]


def test_engineer_is_told_when_the_real_data_loaded_but_the_code_after_it_failed():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.dataset_discovery import DatasetCandidate
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    cols = ["duration", "protocol_type", "target", "attack_type"]
    agent = EngineerAgent(sandbox=type("N", (), {"network_enabled": True})())
    agent._asked_for_real_data, agent._datasets_block = False, "VERIFIED DATASETS ..."
    agent._candidates = [DatasetCandidate(source="huggingface", name="Pakapak/kdd_cup_1999 (kdd_df.csv)", load="",
                                          columns=cols)]
    out = (f"Columns: {cols}\nFailed to load KDD Cup 1999 dataset: 'label'\nSynthetic dataset shape: (10000, 20)\n"
           "DATA_SOURCE: synthetic\n")
    problem = agent._problem(ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=out))
    assert "LOADED" in problem and "Failed to load KDD Cup 1999 dataset: 'label'" in problem
    assert "the label is probably target, attack_type" in problem


def test_capped_get_stops_reading_when_range_is_ignored(monkeypatch):
    """The OpenML CSV export ignores Range and sends the whole file: reading must stop at max_bytes."""
    import httpx
    sent = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(1000):
                sent.append(1)
                yield b"x" * 1000

    class Transport(httpx.AsyncBaseTransport):  # MockTransport reads the whole body first; this one streams
        async def handle_async_request(self, request):
            return httpx.Response(200, stream=Body())

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=Transport(), **kw))
    data = asyncio.run(DatasetFinder()._get("https://example.org/big.csv", max_bytes=5000))
    assert len(data) == 5000 and len(sent) < 50


def test_partial_matches_keep_one_dataset_per_family():
    """"KDD-CUP" matched KDDCup09_appetency, _churn and _upselling, which filled 3 of 4 places."""
    cat = [{"name": n, "did": i, "version": 1} for i, n in
           enumerate(["KDDCup09_appetency", "KDDCup09_churn", "KDDCup09_upselling", "kddcup"])]
    names = [e["name"] for e in openml_matches(cat, ["KDD-CUP", "kddcup09"], limit=4)]
    assert names == ["kddcup", "KDDCup09_appetency"]
