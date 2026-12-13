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
        if "data/v1/download/900" in url:
            return b"@relation g\n@attribute x numeric\n@data\n1\n"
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
        if "data/v1/download/200" in url:  # the ARFF file of dataset 2 (file id 200): its header names the columns
            assert max_bytes
            return (b"@relation esol\n@attribute smiles string\n@attribute 'logS' numeric\n@attribute row numeric\n"
                    b"@data\nCCO,-0.77,1\n")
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
    assert openml.load.startswith("df = read_openml(2)")
    assert openml.columns == ["smiles", "logS", "row"] and openml.target == "logS" and "fetch_openml" not in openml.load
    assert hf.url.endswith("/lab/esol/resolve/main/train.csv") and hf.columns == ["smiles", "logS"]
    assert "license: mit" in hf.note and "test.csv" in hf.note and "big.csv" not in hf.note
    assert not any("gated" in u for u in urls)
    text = format_candidates(found)
    assert "VERIFIED DATASETS" in text and "read_openml(2)" in text and 'pd.read_csv(fetch("https://' in text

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
    ideation = AgentFactory(s).create("ideation")
    assert ideation._dataset_finder is not None  # ideation is shown datasets that exist ...
    namer = ideation._dataset_namer  # ... searched by names from the engineer's model
    assert namer.args[1].model_name == AgentFactory(s).create("engineer")._model_config.model_name
    s.sandbox.dataset_discovery = False
    assert AgentFactory(s).create("engineer")._dataset_finder is None
    assert AgentFactory(s).create("ideation")._dataset_finder is None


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


def test_partial_matches_must_fit_the_experiment():
    """Names found by a partial match in real runs, for the topics they were found for."""
    from kiwis.execution.dataset_discovery import context_tokens, fits_context

    def ok(name, term, topic, names=()):
        return fits_context(name, term, context_tokens(topic, list(names)))

    intrusion = "network intrusion detection with anomaly detection methods"
    assert not ok("KDDCup09_appetency", "KDD-CUP", intrusion, ["kddcup99"])  # a marketing table
    assert ok("kdd_cup_1999", "KDD-CUP", intrusion) and ok("KDDCup99", "kddcup", intrusion)
    sentiment = "sentiment classification of short product reviews"
    assert not ok("IMDB.drama", "imdb", sentiment) and not ok("IMDb-Indonesian-Movies", "imdb", sentiment)
    assert not ok("augmented-glue-sst2", "sst2", sentiment) and ok("SST2_Subset", "sst2", sentiment)
    digits = "handwritten digit classification with small neural networks"
    assert ok("mnist_784", "mnist", digits) and not ok("MindBigData2022_MNIST_MU", "mnist", digits)
    assert not ok("mnist_rotation", "mnist", digits) and ok("Fashion-MNIST", "mnist", digits, ["fashion-mnist"])
    fraud = "credit card fraud detection on imbalanced tabular transaction data"
    assert ok("CreditCardSubset", "creditcard", fraud) and ok("creditcardfraudtraining", "creditcard", fraud)
    assert ok("Creditcard-fraud-detection", "creditcard", fraud) and not ok("credit-card-clients", "credit card", fraud)
    assert ok("adult_income_p", "adult", "income prediction from census data with gradient boosting")
    assert ok("MoleculeNet_Lipophilicity", "lipophilicity", "graph neural networks for molecular property prediction")


def test_finder_drops_partial_matches_about_something_else():
    cat = [_entry(1, "KDDCup09_appetency"), _entry(2, "KDDCup99")]

    async def get(url, max_bytes=None):
        if "data/list" in url:
            return json.dumps({"data": {"dataset": cat}}).encode()
        if "data/features" in url:
            return json.dumps({"data_features": {"feature": [{"name": "x"}]}}).encode()
        if "data/v1/download" in url:
            return b"@attribute x numeric\n@attribute label {normal,attack}\n@data\n1,normal\n"
        if "api/datasets?search=" in url:
            return json.dumps([{"id": "someone/credit-card-clients"}]).encode()
        raise AssertionError(url)

    found = asyncio.run(DatasetFinder(get=get)({}, "network intrusion detection", names=["KDD-CUP"]))
    assert [c.name.split(" ")[0] for c in found] == ["KDDCup99"]
    assert asyncio.run(DatasetFinder(get=get)({}, "credit card fraud", names=["credit card"])) == []


def test_arff_columns():
    from kiwis.execution.dataset_discovery import arff_columns
    head = (b"% comment\n@RELATION adult\n@attribute 'age' {0,1}\n@ATTRIBUTE \"native country\" string\n"
            b"@attribute class {<=50K,>50K}\n")
    assert arff_columns(head + b"@data\n0,'United-States',>50K\n") == ["age", "native country", "class"]
    assert arff_columns(head) == []  # header cut before @data: unverified
    assert arff_columns(head + b"@DATA\n{0 1, 2 >50K}\n") == []  # sparse rows: read_openml cannot read them


def test_openml_loader_reads_arff(tmp_path, monkeypatch):
    """The helper the scripts copy, run on a cached ARFF file with quoted names and values, '?' and a comment."""
    import pytest
    pytest.importorskip("pandas")  # the sandbox has it; the development environment may not
    from kiwis.execution.dataset_discovery import DATA_LOADER
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "openml_7.arff").write_text(
        "@relation t\n@attribute 'age' numeric\n@attribute \"work class\" {Private,'Self-emp'}\n"
        "@attribute class {a,b}\n@data\n% a comment\n39, Private,a\n?,'Self-emp',b\n")
    ns = {}
    exec(DATA_LOADER, ns)
    df = ns["read_openml"](7)
    assert list(df.columns) == ["age", "work class", "class"] and df.shape == (2, 3)
    assert df["work class"].tolist() == ["Private", "Self-emp"] and df["age"].isna().tolist() == [False, True]


def test_timeout_hint_says_where_the_time_went():
    from kiwis.agents.engineer_agent import timeout_hint
    assert "BEFORE the data had loaded" in timeout_hint("") and "fetch(url)" in timeout_hint("")
    resumed = timeout_hint("loading data...\ndownloading https://x/creditcard.csv from 40 MB...\n")
    assert "resumes it in the next run" in resumed and "do not switch" in resumed
    assert "'loading data...'" in timeout_hint("loading data...\n") and "BEFORE" in timeout_hint("loading data...\n")
    after = timeout_hint("loading\n(14240, 31)\nseed 0 done\n")
    assert "AFTER the data loaded" in after and "'seed 0 done'" in after


def test_hub_files_too_big_to_download_in_time_are_skipped():
    """fetch resumes a download over several attempts: the 150 MB creditcard.csv is kept, 1 GB files are not."""
    from kiwis.execution.dataset_discovery import _hf_files
    info = {"siblings": [{"rfilename": "creditcard.csv", "size": 150_828_752}, {"rfilename": "huge.csv", "size": 10**9},
                         {"rfilename": "small.csv", "size": 5_000_000}]}
    assert sorted(_hf_files(info)) == [("creditcard.csv", 150_828_752), ("small.csv", 5_000_000)]


def _run_loader(tmp_path, monkeypatch, arff, drop_first=False, busy_first=False, short_first=False):
    """read_openml(42) against a fake server that answers Range requests (the first one dropping after 20 bytes if
    ``drop_first``). pandas is replaced by a stub: only the download is tested. Returns (result, Range headers)."""
    import http.client
    import types
    import urllib.request
    from kiwis.execution.dataset_discovery import DATA_LOADER

    import time
    import urllib.error

    ranges, calls = [], []
    monkeypatch.setattr(time, "sleep", lambda s: None)

    class Resp:
        def __init__(self, chunks, status=206, length=None):
            self.status, self._chunks = status, list(chunks)
            self.headers = {"Content-Length": str(length)} if length is not None else {}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            chunk = self._chunks.pop(0) if self._chunks else b""
            if isinstance(chunk, Exception):
                raise chunk
            return chunk

    def urlopen(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        calls.append(url)
        if busy_first and len(calls) == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        if "api/v1/json/data/42" in url:
            return Resp([b'{"data_set_description": {"url": "https://x/f.arff"}}'], 200)
        ranges.append(req.headers["Range"])
        start = int(req.headers["Range"].split("=")[1].rstrip("-"))
        if drop_first and len(ranges) == 1:
            return Resp([arff[start:start + 20], http.client.IncompleteRead(b"", 10)])
        if short_first and len(ranges) == 1:  # announces the whole file, sends 20 bytes, closes without an error
            return Resp([arff[start:start + 20]], length=len(arff) - start)
        return Resp([arff[start:]])

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace(read_csv=lambda buf, **kw: (buf.getvalue(), kw["names"])))
    monkeypatch.chdir(tmp_path)
    ns = {}
    exec(DATA_LOADER, ns)
    return ns["read_openml"](42), ranges


def test_openml_loader_resumes_a_dropped_download(tmp_path, monkeypatch):
    """read_openml looks the ARFF file up by dataset id and resumes with a Range request when the connection drops
    (seen with the 128 MB MNIST file)."""
    arff = b"@relation t\n@attribute a numeric\n@data\n1\n2\n"
    (body, names), ranges = _run_loader(tmp_path, monkeypatch, arff, drop_first=True)
    assert names == ["a"] and body.strip() == "1\n2"
    assert ranges == ["bytes=0-", "bytes=20-"]  # the second request resumes at byte 20
    assert (tmp_path / "data" / "openml_42.arff").read_bytes() == arff
    assert not (tmp_path / "data" / "openml_42.arff.part").exists()


def test_openml_loader_resumes_the_download_of_an_earlier_run(tmp_path, monkeypatch):
    """A run killed by the time limit leaves data/openml_<id>.arff.part; the next attempt continues from there
    instead of downloading the whole file again (MNIST never finished in 300 s otherwise)."""
    arff = b"@relation t\n@attribute a numeric\n@data\n1\n2\n"
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "openml_42.arff.part").write_bytes(arff[:25])
    (body, _), ranges = _run_loader(tmp_path, monkeypatch, arff)
    assert ranges == ["bytes=25-"] and body.strip() == "1\n2"


def test_fetch_resumes_when_the_connection_closes_early_without_an_error(tmp_path, monkeypatch):
    """resp.read(n) returns b"" when the server closes early: a MNIST download stopped at 42 of 128 MB, and the cut
    file was parsed into 23 288 rows with a last row of NaN. The size announced by Content-Length is checked."""
    arff = b"@relation t\n@attribute a numeric\n@data\n1\n2\n"
    (body, _), ranges = _run_loader(tmp_path, monkeypatch, arff, short_first=True)
    assert ranges == ["bytes=0-", "bytes=20-"] and body.strip() == "1\n2"


def test_openml_loader_waits_when_openml_is_busy(tmp_path, monkeypatch):
    """OpenML answers 429 Too Many Requests when several runs query it at once: wait and retry, do not fail."""
    arff = b"@relation t\n@attribute a numeric\n@data\n1\n2\n"
    (body, _), ranges = _run_loader(tmp_path, monkeypatch, arff, busy_first=True)
    assert ranges == ["bytes=0-"] and body.strip() == "1\n2"


def test_fetch_names_the_file_after_the_url_and_reuses_it(tmp_path, monkeypatch):
    import types
    import urllib.request
    from kiwis.execution.dataset_discovery import DATA_LOADER

    calls = []

    class Resp:
        status, headers = 200, {}
        def __init__(self):
            self._chunks = [b"a,b\n1,2\n"]
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return self._chunks.pop(0) if self._chunks else b""

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: calls.append(req.full_url) or Resp())
    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace())
    monkeypatch.chdir(tmp_path)
    ns = {}
    exec(DATA_LOADER, ns)
    url = "https://huggingface.co/datasets/lab/cc/resolve/main/creditcard.csv"
    path = ns["fetch"](url)
    assert path.startswith("data/") and path.endswith("creditcard.csv") and open(path).read() == "a,b\n1,2\n"
    assert ns["fetch"](url) == path and calls == [url]  # the second call reuses the file
