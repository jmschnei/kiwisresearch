"""Readiness for a local run with Ollama: provider wire format, tolerant JSON parsing, `kiwis check`, the
Ollama config file and the CLI run. Uses a fake Ollama server; no model is ever called."""

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from kiwis.agents.parsing import extract_json, strip_thinking
from kiwis.config.settings import Settings
from kiwis.models.base import ChatMessage, ModelConfig


class FakeOllama:
    """GET /api/tags lists ``models``; POST /api/chat and /api/embed answer from ``chat_reply`` / ``embed_reply``."""

    def __init__(self, models=("llama3.2:3b", "nomic-embed-text:latest")):
        self.models, self.requests = list(models), []
        self.chat_reply = {"message": {"role": "assistant", "content": "ready"}, "done": True, "done_reason": "stop"}
        self.embed_reply = {"embeddings": [[0.1, 0.2], [0.3, 0.4]]}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, payload):
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._send(200, {"models": [{"name": m} for m in outer.models]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                outer.requests.append((self.path, body))
                if body.get("model") not in outer.models and body.get("model") + ":latest" not in outer.models:
                    return self._send(404, {"error": f"model '{body.get('model')}' not found"})
                self._send(200, outer.chat_reply if self.path == "/api/chat" else outer.embed_reply)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def ollama():
    s = FakeOllama()
    yield s
    s.httpd.shutdown()


def provider(server, **kw):
    from kiwis.models.providers.ollama_provider import OllamaProvider
    return OllamaProvider(base_url=server.url, **kw)


# ------------------------------------------------------------------ provider

def test_chat_uses_native_api_with_context_window_and_limits(ollama):
    p = provider(ollama, context_window=16384)
    cfg = ModelConfig(model_name="llama3.2:3b", temperature=0.3, max_tokens=2048, stop_sequences=["END"])
    out = asyncio.run(p.chat([ChatMessage("system", "s"), ChatMessage("user", "u")], cfg))
    path, body = ollama.requests[0]
    assert out.content == "ready" and path == "/api/chat" and body["stream"] is False
    assert body["options"] == {"temperature": 0.3, "num_predict": 2048, "num_ctx": 16384, "stop": ["END"]}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_missing_model_says_how_to_pull_it(ollama):
    with pytest.raises(RuntimeError, match="ollama pull qwen9:1b"):
        asyncio.run(provider(ollama).chat([ChatMessage("user", "x")], ModelConfig(model_name="qwen9:1b")))


def test_truncated_reply_is_logged(ollama, caplog):
    ollama.chat_reply = {"message": {"content": '{"a": '}, "done": True, "done_reason": "length"}
    with caplog.at_level("WARNING"):
        asyncio.run(provider(ollama).chat([ChatMessage("user", "x")], ModelConfig(model_name="llama3.2:3b")))
    assert "truncated" in caplog.text


def test_embeddings_use_the_embedding_model(ollama):
    p = provider(ollama, default_model="llama3.2:3b", embedding_model="nomic-embed-text")
    assert asyncio.run(p.embed(["a", "b"])) == [[0.1, 0.2], [0.3, 0.4]]
    assert ollama.requests[-1] == ("/api/embed", {"model": "nomic-embed-text", "input": ["a", "b"]})
    with pytest.raises(RuntimeError):
        asyncio.run(provider(ollama, embedding_model="not-pulled").embed(["a"]))


# ------------------------------------------------------------------ tolerant JSON parsing

@pytest.mark.parametrize("text", [
    '```json\n{"a": 1}\n```',
    '```\n{"a": 1}\n```',
    '{"a": 1}',
    'Sure! Here is the result:\n{"a": 1}\nHope this helps.',
    '<think>first {"a": 0} maybe</think>\n```json\n{"a": 1}\n```',
    '```json\n{"a": 1,}\n```\nCorrected: {"a": 1}',
])
def test_extract_json_accepts_what_small_models_produce(text):
    assert extract_json(text) == {"a": 1}


def test_extract_json_returns_none_without_an_object():
    assert extract_json("no json here [1, 2]") is None and extract_json("") is None
    assert strip_thinking("<think>x</think> answer") == "answer"


def test_ideation_survives_bare_json_and_a_bad_index():
    from kiwis.agents import IdeationAgent
    from kiwis.orchestrator.pipeline import PipelineState

    class LLM:
        async def chat(self, messages, config):
            return ChatMessage("assistant", 'Here you go: {"hypotheses": [{"hypothesis": "H1"}], "top_hypothesis_index": 7}')

    state = PipelineState(research_topic="t")
    asyncio.run(IdeationAgent(llm_provider=LLM(), model_config=ModelConfig(model_name="m")).execute(state))
    assert state.hypothesis == "H1"


# ------------------------------------------------------------------ config + embeddings wiring

def test_ollama_config_file_loads_and_wires_every_agent(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from kiwis.orchestrator.agent_factory import AgentFactory
    s = Settings.from_file(ROOT / "kiwis_config.ollama.yaml")
    o = s.providers.providers["ollama"]
    assert (o.context_window, o.timeout_seconds, o.embedding_model) == (16384, 900, "nomic-embed-text")
    assert s.pipeline.peer_review_critique_rounds == 1 and s.sandbox.mode == "docker"
    factory = AgentFactory(s)
    for role in ("ideation", "librarian", "experiment_architect", "engineer", "data_analyst", "writer", "reviewer"):
        agent = factory.create(role)
        assert agent._model_config.model_name == "llama3.2:3b"
        assert type(agent._llm).__name__ == "OllamaProvider" and agent._llm._context_window == 16384
    embed_fn, tag = factory._embed_fn()
    assert tag == "ollama_nomic-embed-text" and embed_fn.__self__._embedding_model == "nomic-embed-text"


def test_openai_embeddings_win_when_a_key_is_set(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    from kiwis.orchestrator.agent_factory import AgentFactory
    assert AgentFactory(Settings.from_file(ROOT / "kiwis_config.ollama.yaml"))._embed_fn()[1] == "openai"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert AgentFactory(Settings())._embed_fn() == (None, None)  # no key, no Ollama embedding model


# ------------------------------------------------------------------ kiwis check

def ollama_settings(server, **sandbox):
    s = Settings.from_file(ROOT / "kiwis_config.ollama.yaml")
    s.providers.providers["ollama"].base_url = server.url
    for k, v in sandbox.items():
        setattr(s.sandbox, k, v)
    return s


def test_check_passes_without_calling_the_model(ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    from kiwis.preflight import format_report, run_checks
    results = asyncio.run(run_checks(ollama_settings(ollama)))
    model = [r for r in results if r.name.startswith("ollama:llama3.2:3b")]
    assert len(model) == 1 and model[0].ok and "writer" in model[0].name  # one entry for all 7 agents
    assert any(r.name.startswith("embeddings") and r.ok for r in results)
    assert not any(path == "/api/chat" for path, _ in ollama.requests)  # no generation without --ping
    assert "Ready to run." in format_report(results)


def test_check_ping_and_failures(ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    from kiwis.preflight import format_report, run_checks
    results = asyncio.run(run_checks(ollama_settings(ollama), ping=True))
    assert "'ready'" in [r for r in results if r.name.startswith("ollama:")][0].detail

    ollama.models = ["nomic-embed-text:latest"]  # chat model not pulled
    report = format_report(asyncio.run(run_checks(ollama_settings(ollama))))
    assert "ollama pull llama3.2:3b" in report and "1 required check(s) failed" in report

    s = ollama_settings(ollama)
    s.providers.providers["ollama"].base_url = "http://127.0.0.1:9"  # nothing listens there
    assert "ollama serve" in format_report(asyncio.run(run_checks(s)))


def test_check_cli_exit_code(ollama, monkeypatch, tmp_path, capsys):
    from kiwis import cli
    cfg = tmp_path / "c.yaml"
    text = (ROOT / "kiwis_config.ollama.yaml").read_text().replace("http://localhost:11434", ollama.url)
    cfg.write_text(text)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    with pytest.raises(SystemExit) as e:
        cli.main(["check", "-c", str(cfg)])
    assert e.value.code == 0 and "Ready to run." in capsys.readouterr().out
    ollama.models = []
    with pytest.raises(SystemExit) as e:
        cli.main(["check", "-c", str(cfg)])
    assert e.value.code == 1


# ------------------------------------------------------------------ CLI research run

def test_cli_research_writes_a_run_folder_with_sandbox(tmp_path, monkeypatch):
    """`kiwis research` must wire the sandbox and the output folder (it used to run without either)."""
    from kiwis import cli
    from kiwis.orchestrator import pipeline as pl
    seen = {}

    async def fake_run(self, topic, hypothesis=""):
        factory = self._agent_factory.__self__
        seen.update(sandbox=factory._sandbox, out=factory._output_dir, topic=topic)
        return pl.PipelineState(research_topic=topic)

    monkeypatch.setattr(pl.ResearchPipeline, "run", fake_run)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f'paths:\n  output: "{tmp_path / "out"}"\nsandbox:\n  mode: "isolated"\nmemory:\n  enabled: false\n')
    state = asyncio.run(cli.run_research("graph nets", config_path=str(cfg)))
    assert state.research_topic == "graph nets" and seen["sandbox"] is not None
    run_dirs = list((tmp_path / "out" / "runs").iterdir())
    assert len(run_dirs) == 1 and seen["out"] == run_dirs[0] and (run_dirs[0] / "state.json").exists()


# ------------------------------------------------------------------ shapes seen in the first llama3.2:3b run

def test_paper_with_nested_text_is_flattened():
    from kiwis.agents.parsing import normalize_paper
    paper = normalize_paper({"title": {"text": "T"}, "abstract": {"text": "A \\cite{k}."},
                             "sections": {"introduction": {"text": "I"}, "method": ["p1", {"content": "p2"}]}})
    assert paper["title"] == "T" and paper["abstract"] == "A \\cite{k}."
    assert paper["sections"] == {"introduction": "I", "method": "p1\n\np2"}
    listed = normalize_paper({"sections": [{"title": "Related Work", "text": "R"}]})
    assert listed["sections"] == {"related_work": "R"} and listed["title"] == "Untitled"


def test_reviewer_accepts_a_nested_draft():
    from kiwis.agents import ReviewerAgent
    from kiwis.orchestrator.pipeline import PipelineState
    seen = {}

    class LLM:
        async def chat(self, messages, config):
            seen.setdefault("prompt", messages[-1].content)  # the review prompt (a reformat request may follow)
            return ChatMessage("assistant", '{"overall_score": 5, "decision": "major_revision"}')

    state = PipelineState(research_topic="t")
    state.paper_draft = {"content": {"title": "T", "abstract": {"text": "Nested abstract"},
                                     "sections": {"introduction": {"text": "Intro"}}}}
    asyncio.run(ReviewerAgent(llm_provider=LLM(), model_config=ModelConfig(model_name="m")).execute(state))
    assert "Nested abstract" in seen["prompt"] and "Intro" in seen["prompt"]


def test_cli_saves_state_when_a_phase_fails(tmp_path, monkeypatch):
    from kiwis import cli
    from kiwis.orchestrator import pipeline as pl

    async def failing_run(self, topic, hypothesis=""):
        self._state = pl.PipelineState(research_topic=topic, hypothesis="kept")
        raise RuntimeError("Peer review failed")

    monkeypatch.setattr(pl.ResearchPipeline, "run", failing_run)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f'paths:\n  output: "{tmp_path / "out"}"\nsandbox:\n  mode: "isolated"\nmemory:\n  enabled: false\n')
    with pytest.raises(RuntimeError):
        asyncio.run(cli.run_research("t", config_path=str(cfg)))
    run_dir = next((tmp_path / "out" / "runs").iterdir())
    assert json.loads((run_dir / "state.json").read_text())["hypothesis"] == "kept"


def test_extract_json_repairs_latex_escapes():
    raw = '```json\n{"title": "T", "abstract": "GNNs \\cite{a} help \\textbf{a lot}.\\nNew line", "x": "\\frac{1}{2}"}\n```'
    data = extract_json(raw)
    assert data["abstract"] == "GNNs \\cite{a} help \\textbf{a lot}.\nNew line" and data["x"] == "\\frac{1}{2}"
    assert extract_json('{"a": "\\\\cite{k}"}') == {"a": "\\cite{k}"}  # already valid: untouched


@pytest.mark.parametrize("reply, expected", [
    ("Here:\n```python\nprint(1)\n```", "print(1)\n"),
    ("```\nprint(2)\n```", "print(2)\n"),
    ('```json\n{"action": "new_code", "code": "print(3)"}\n```', "print(3)"),
    ("```python\nimport numpy\nprint(4)", "import numpy\nprint(4)"),  # cut by the token limit
    ("I cannot do that.", None),
])
def test_extract_code(reply, expected):
    from kiwis.agents.parsing import extract_code
    assert extract_code(reply) == expected


def test_metrics_prefer_results_json():
    from kiwis.agents.engineer_agent import EngineerAgent
    out = "epoch 1\ntest_mae_proposed: 0.9\ntest_mae_proposed: 0.41\nbaseline mae = 0.5\nRESULTS_JSON: {\"mae\": 0.41, \"ok\": true}\n"
    # the printed baseline left out of RESULTS_JSON is added; the printed duplicate of "mae" is not
    assert EngineerAgent._extract_metrics(out) == {"mae": 0.41, "baseline_mae": 0.5}
    assert EngineerAgent._extract_metrics(out.replace("RESULTS_JSON", "x")) == {"test_mae_proposed": 0.41, "baseline_mae": 0.5}
    assert EngineerAgent._extract_metrics("RESULTS_JSON: {'mae_rf': 0.03, 'n': 2}") == {"mae_rf": 0.03, "n": 2.0}


def _seeds(**metrics):
    """SEED_RESULTS lines for 3 seeds around the given metrics (offsets -d, 0, +d, so the means are the given
    values): a good run repeats over seeds, and the seeds change the results a little."""
    import json as _json
    return "".join(f"SEED_RESULTS: {_json.dumps({'seed': i, **{k: v + (i - 1) * 1e-3 for k, v in metrics.items()}})}\n"
                   for i in range(3))


class _Sandbox:
    def __init__(self, outcomes):
        self.outcomes, self.codes = list(outcomes), []

    async def execute_python(self, code, filename="experiment.py"):
        from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
        self.codes.append(code)
        ok = self.outcomes.pop(0)
        return ExecutionResult(status=ExecutionStatus.SUCCESS if ok else ExecutionStatus.FAILED,
                               stdout=_seeds(acc=0.9) + 'RESULTS_JSON: {"acc": 0.9}' if ok else "", stderr="" if ok else "NameError: x")


class _Coder:
    def __init__(self):
        self.prompts = []

    async def chat(self, messages, config):
        self.prompts.append(messages[-1].content)
        return ChatMessage("assistant", f"```python\nprint('v{len(self.prompts)}')\n```")


def test_engineer_debugs_until_it_runs():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.orchestrator.pipeline import PipelineState
    sandbox, llm, state = _Sandbox([False, False, True]), _Coder(), PipelineState(research_topic="t")
    state.experiment_plan = {"metrics": ["MAE", {"name": "RMSE"}]}
    out = asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=sandbox).execute(state))
    assert out.data["experiment_status"] == "completed_after_debug" and out.data["bug_count"] == 2
    assert state.execution_results["metrics"] == {"acc": 0.9} and sandbox.codes[-1] == "print('v3')\n"
    assert "NameError" in llm.prompts[1] and "NO network" not in llm.prompts[0]  # limits live in the system prompt


def test_engineer_gives_up_after_max_iterations_and_analyst_does_not_invent():
    from kiwis.agents.data_analyst_agent import DataAnalystAgent
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="t")
    out = asyncio.run(EngineerAgent(llm_provider=_Coder(), model_config=ModelConfig(model_name="m"),
                                    sandbox=_Sandbox([False] * 4), max_debug_iterations=3).execute(state))
    assert out.data["experiment_status"] == "failed" and "NameError" in state.execution_results["stderr"]

    class NoCall:
        async def chat(self, *a):
            raise AssertionError("the analyst must not ask the model to analyse missing results")

    asyncio.run(DataAnalystAgent(llm_provider=NoCall(), model_config=ModelConfig(model_name="m")).execute(state))
    assert state.analysis["results_available"] is False and state.analysis["conclusions"] == []
    assert "NameError" in state.analysis["limitations"][0]
    assert "Execution Results: NONE" in WriterAgent._results_block(state)


def test_llm_transcripts_are_written(tmp_path):
    from kiwis.models.usage import MeteredProvider, UsageTracker

    class Echo:
        async def chat(self, messages, config):
            return ChatMessage("assistant", "raw reply")

    p = MeteredProvider(Echo(), UsageTracker(), agent="writer", transcript_dir=tmp_path / "llm")
    asyncio.run(p.chat([ChatMessage("system", "sys"), ChatMessage("user", "hello")], ModelConfig(model_name="m")))
    asyncio.run(p.chat([ChatMessage("user", "again")], ModelConfig(model_name="m")))
    files = sorted(f.name for f in (tmp_path / "llm").iterdir())
    assert files == ["01-writer.md", "02-writer.md"]
    text = (tmp_path / "llm" / "01-writer.md").read_text()
    assert "## system\n\nsys" in text and "## reply\n\nraw reply" in text


def test_trailing_commas_do_not_select_a_nested_object():
    """Seen with llama3.2:3b: a trailing comma made the outer object invalid and the first table was returned."""
    raw = '```json\n{"title": "T", "sections": {"intro": {"text": "I", "references": ["\\\\cite{a}", "\\\\cite{b}",]}},\n' \
          ' "tables": [{"caption": "c", "content": "x"}]}\n```'
    from kiwis.agents.parsing import normalize_paper
    paper = normalize_paper(extract_json(raw))
    assert paper["title"] == "T" and paper["sections"] == {"intro": "I \\cite{a,b}"}


def test_a_pasted_bibliography_is_not_turned_into_citations():
    from kiwis.agents.parsing import normalize_paper
    refs = [f"\\cite{{k{i}}}" for i in range(10)]
    assert normalize_paper({"sections": {"results": {"text": "R", "references": refs}}})["sections"] == {"results": "R"}


class _Scripted:
    """Replies in order; records each request."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    async def chat(self, messages, config):
        self.requests.append(messages)
        return ChatMessage("assistant", self.replies.pop(0))


def test_chat_json_asks_once_to_reformat_a_markdown_answer():
    from kiwis.agents.parsing import REFORMAT_PROMPT, chat_json
    llm = _Scripted("**Overall Verdict:** Borderline", '```json\n{"overall_verdict": "Borderline"}\n```')
    text, data = asyncio.run(chat_json(llm, [ChatMessage("user", "review")], ModelConfig(model_name="m")))
    assert data == {"overall_verdict": "Borderline"} and text.startswith("**Overall")
    assert [m.role for m in llm.requests[1]] == ["user", "assistant", "user"] and llm.requests[1][-1].content == REFORMAT_PROMPT
    ok = _Scripted('{"a": 1}')
    assert asyncio.run(chat_json(ok, [ChatMessage("user", "x")], ModelConfig(model_name="m")))[1] == {"a": 1}
    assert len(ok.requests) == 1  # no retry when the first answer parses
    fragment = _Scripted('{"caption": "table"}', '{"title": "T", "sections": {"a": "b"}}')
    data = asyncio.run(chat_json(fragment, [ChatMessage("user", "x")], ModelConfig(model_name="m"), required=("sections",)))[1]
    assert data["sections"] == {"a": "b"}
    worse = _Scripted('{"caption": "table"}', "no json")
    assert asyncio.run(chat_json(worse, [ChatMessage("user", "x")], ModelConfig(model_name="m"), required=("sections",)))[1] == {"caption": "table"}


def test_reviewer_keeps_a_prose_review_and_cleans_fields():
    from kiwis.agents import ReviewerAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="t")
    state.paper_draft = {"content": {"title": "T", "abstract": "A", "sections": {"introduction": "I"}}}
    agent = ReviewerAgent(llm_provider=_Scripted("Looks weak.", "still prose"), model_config=ModelConfig(model_name="m"))
    out = asyncio.run(agent.execute(state))
    assert out.data["verdict"] == "unparsed" and state.review_feedback[-1]["review_text"] == "Looks weak."
    cleaned = ReviewerAgent._clean({"overall_verdict": "Borderline - needs work", "weaknesses": ["vague"],
                                    "required_changes": "none"})
    assert cleaned == {"overall_verdict": "Borderline", "weaknesses": [{"description": "vague"}], "required_changes": []}
    assert ReviewerAgent._clean({"overall_verdict": "Accept | Borderline | Reject"})["overall_verdict"] == "unknown"


# ------------------------------------------------------------------ sandbox network access

def test_engineer_prompt_follows_sandbox_network():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.isolated_sandbox import IsolatedSandbox
    offline = EngineerAgent(sandbox=IsolatedSandbox(timeout=5)).system_prompt()
    online = EngineerAgent(sandbox=IsolatedSandbox(timeout=5, network=True)).system_prompt()
    assert "NO network access" in offline and "Internet access is available" not in offline
    assert "Internet access is available" in online and "NO network access" not in online
    assert "{environment}" not in online and "DATA_SOURCE" in online


def test_data_source_reaches_analyst_and_writer():
    from kiwis.agents.data_analyst_agent import DataAnalystAgent
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    class NetSandbox(_Sandbox):
        network_enabled = True

        async def execute_python(self, code, filename="experiment.py"):
            return ExecutionResult(status=ExecutionStatus.SUCCESS,
                                   stdout="DATA_SOURCE: ESOL (https://example.org/delaney.csv)\nmae: 0.5\n" + _seeds(mae=0.5))

    state, llm = PipelineState(research_topic="t"), _Scripted("```python\nprint(1)\n```", '{"conclusions": ["c"]}')
    asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=NetSandbox([])).execute(state))
    assert state.execution_results["data_sources"] == ["ESOL (https://example.org/delaney.csv)"]
    assert state.execution_results["network"] is True and "download the real data" in llm.requests[0][-1].content
    asyncio.run(DataAnalystAgent(llm_provider=llm, model_config=ModelConfig(model_name="m")).execute(state))
    assert "ESOL (https://example.org/delaney.csv)" in llm.requests[1][-1].content
    assert "ESOL" in WriterAgent._results_block(state) and "synthetic or small bundled" not in WriterAgent._results_block(state)
    state.execution_results.pop("data_sources")
    assert "did not report its data source" in WriterAgent._results_block(state)


def test_network_setting_reaches_sandbox_and_check(tmp_path, ollama, monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    from kiwis.execution.factory import make_sandbox
    from kiwis.preflight import format_report, run_checks
    s = ollama_settings(ollama, mode="isolated", network_isolated=False)
    assert make_sandbox(s, tmp_path).network_enabled is True
    assert "[WARN] sandbox network: ENABLED" in format_report(asyncio.run(run_checks(s)))
    s.sandbox.network_isolated = True
    assert make_sandbox(s, tmp_path).network_enabled is False
    assert "sandbox network" not in format_report(asyncio.run(run_checks(s)))
    mixed = Settings.from_file(ROOT / "kiwis_config.ollama-mixed.yaml")
    assert mixed.sandbox.network_isolated is False and mixed.agents.engineer.model == "qwen3-coder:30b"


def test_failed_download_gets_another_try_when_online():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    class Net:
        network_enabled = True

        def __init__(self):
            self.outputs = ["Error loading data: HTTP Error 404: Not Found\nDATA_SOURCE: synthetic\nmae: 0.9\n",
                            "DATA_SOURCE: ESOL https://x/delaney.csv\nmae: 0.5\n"]

        async def execute_python(self, code, filename="experiment.py"):
            return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=self.outputs.pop(0) + _seeds(mae=0.5))

    llm, state = _Coder(), PipelineState(research_topic="t")
    out = asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=Net()).execute(state))
    assert out.data["bug_count"] == 1 and "HTTP Error 404" in llm.prompts[1] and "different, real public source" in llm.prompts[1]
    assert state.execution_results["data_sources"] == ["ESOL https://x/delaney.csv"]

    offline = _Sandbox([True])  # offline sandbox: synthetic data is the expected outcome, no retry
    asyncio.run(EngineerAgent(llm_provider=_Coder(), model_config=ModelConfig(model_name="m"), sandbox=offline).execute(state))
    assert len(offline.codes) == 1


def test_raw_newlines_in_strings_and_largest_object_wins():
    raw = '```json\n{"title": "T", "abstract": "line one\n\nline two", "tables": [{"caption": "c", "content": "x"}]}\n```'
    assert extract_json(raw)["title"] == "T"
    assert extract_json('{"a": 1} and {"b": {"c": 2, "d": 3}}') == {"b": {"c": 2, "d": 3}}


def test_metric_ranking_is_computed_not_guessed():
    from kiwis.agents.data_analyst_agent import metric_ranking
    text = metric_ranking({"test_mae_linear_regression": 0.078, "test_mae_proposed": 0.15, "Random_Forest_MAE": 0.70,
                           "acc_proposed": 0.8, "acc_baseline": 0.9, "epochs": 50})
    assert "MAE (lower is better), best first: test_mae_linear_regression = 0.078 < test_mae_proposed = 0.15" in text
    assert "-> best: test_mae_linear_regression" in text and "-> best: acc_baseline" in text and "epochs" not in text
    assert metric_ranking({"mae": 1.0}) == "" and metric_ranking({}) == ""
    assert "-> tie between p_a, p_b" in metric_ranking({"precision_a": 1.0, "precision_b": 1.0}).replace("precision_", "p_")


def test_numpy_scalars_in_results_line():
    from kiwis.agents.engineer_agent import EngineerAgent
    line = 'RESULTS_JSON: {"mae": 0.07, "rmse": np.float64(0.0979), "r2": numpy.float32(0.5)}'
    assert EngineerAgent._extract_metrics(line) == {"mae": 0.07, "rmse": 0.0979, "r2": 0.5}


def test_reviewer_gets_ground_truth_and_ranking():
    from kiwis.agents import ReviewerAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="t")
    state.paper_draft = {"content": {"title": "T", "abstract": "We beat everything on PCQM4M.", "sections": {"results": "R"}}}
    state.execution_results = {"status": "success", "stdout": "x", "data_sources": ["synthetic"],
                               "metrics": {"mae_proposed": 0.15, "mae_linear": 0.08}}
    llm = _Scripted('{"overall_verdict": "Reject"}')
    asyncio.run(ReviewerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m")).execute(state))
    prompt = llm.requests[0][-1].content
    assert "GROUND TRUTH" in prompt and "synthetic" in prompt and "-> best: mae_linear" in prompt and '"fatal"' in prompt
    state.execution_results = {"status": "failed"}
    assert "produced NO results" in ReviewerAgent._facts(state)


def test_missing_commas_and_ideation_fallback():
    raw = '```json\n{"hypotheses": [{"title": "A",\n "hypothesis": "H one"\n "motivation": "m"\n }], "top_hypothesis_index": 0}\n```'
    assert extract_json(raw)["hypotheses"][0]["hypothesis"] == "H one"
    from kiwis.agents.ideation_agent import _hypothesis_from_text
    assert _hypothesis_from_text('broken {"hypothesis": "GNNs help" "x" ]') == "GNNs help"
    assert _hypothesis_from_text("```json\n{]\n```\n## Graph models predict solubility well") == "Graph models predict solubility well"


def test_results_table_comes_from_metrics_and_fatal_means_reject():
    from kiwis.agents import ReviewerAgent
    from kiwis.agents.writer_agent import WriterAgent
    from kiwis.orchestrator.pipeline import PipelineState
    state = PipelineState(research_topic="t")
    assert WriterAgent._results_tables(state) == []  # no results, no table
    state.execution_results = {"status": "success", "stdout": "x", "data_sources": ["ESOL"],
                               "metrics": {"test_mae_lr": 0.0743066, "test_mae_proposed": 0.1007}}
    table = WriterAgent._results_tables(state)[0]
    assert "test\\_mae\\_lr & 0.07431 \\\\" in table["content"] and "test\\_mae\\_proposed & 0.1007" in table["content"]
    assert table["content"].startswith("\\begin{tabular}{lr}") and "ESOL" in table["caption"]
    # the model's verdict is kept even with a "fatal" weakness: small reviewers misread the ground truth too
    review = ReviewerAgent._clean({"overall_verdict": "Borderline", "weaknesses": [{"severity": "Fatal", "description": "x"}]})
    assert review["overall_verdict"] == "Borderline"


def test_online_engineer_asks_once_for_real_data():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    class Net:
        network_enabled = True

        def __init__(self):
            self.runs = 0

        async def execute_python(self, code, filename="experiment.py"):
            self.runs += 1
            return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout="DATA_SOURCE: synthetic\nmae: 0.5\n" + _seeds(mae=0.5))

    llm, sandbox = _Coder(), Net()
    asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=sandbox).execute(PipelineState(research_topic="t")))
    assert sandbox.runs == 2 and "real public dataset" in llm.prompts[1]  # one nudge, then synthetic is accepted


def test_identical_variants_detection():
    from kiwis.agents.data_analyst_agent import identical_variants, metric_ranking
    same = {"test_mae_proposed": 0.6087, "test_mae_baseline": 0.6087, "test_acc_proposed": 0.92, "test_acc_baseline": 0.92}
    assert identical_variants(same) == ["MAE", "ACC"]
    assert "neither supports nor refutes" in metric_ranking(same)
    # one metric tied but another differs: a real result, not a void comparison
    assert identical_variants({**same, "test_acc_baseline": 0.90}) == []
    assert identical_variants({"mae": 0.5}) == [] and identical_variants({}) == []
    assert "neither supports" not in metric_ranking({"mae_a": 0.4, "mae_b": 0.5})


def test_engineer_asks_twice_when_all_methods_are_identical():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    class Same:
        network_enabled = False

        def __init__(self):
            self.runs = 0

        async def execute_python(self, code, filename="experiment.py"):
            self.runs += 1
            return ExecutionResult(status=ExecutionStatus.SUCCESS,
                                   stdout=_seeds(mae_proposed=0.61, mae_baseline=0.61) + 'RESULTS_JSON: {"mae_proposed": 0.61, "mae_baseline": 0.61}')

    llm, sandbox, state = _Coder(), Same(), PipelineState(research_topic="t")
    asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=sandbox).execute(state))
    # two requests (the second says the first change did nothing), then the tie is accepted
    assert sandbox.runs == 3 and "exactly the same result" in llm.prompts[1]
    assert "did NOT change a single result" not in llm.prompts[1] and "did NOT change a single result" in llm.prompts[2]
    assert "monotonic per-feature transform" in llm.prompts[1]  # rescaling features does not change a tree model
    assert state.execution_results["metrics"] == {"mae_proposed": 0.61, "mae_baseline": 0.61}


def test_engineer_reports_each_attempt_and_why_it_is_fixed():
    """The dashboard shows what happens inside the execution step: each run, its outcome and the reason for a fix."""
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.api.jobs import progress_log
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    good = _seeds(mae_proposed=0.5, mae_baseline=0.7) + 'RESULTS_JSON: {"mae_proposed": 0.5, "mae_baseline": 0.7}'

    class TimeoutThenOk:
        network_enabled = False

        def __init__(self):
            self.runs = 0

        async def execute_python(self, code, filename="experiment.py"):
            self.runs += 1
            if self.runs == 1:
                return ExecutionResult(status=ExecutionStatus.TIMEOUT, stdout="downloading https://x/y.csv from 3 MB...",
                                       execution_time_seconds=300.0)
            return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=good, execution_time_seconds=12.3)

    events = []
    agent = EngineerAgent(llm_provider=_Coder(), model_config=ModelConfig(model_name="m"), sandbox=TimeoutThenOk())
    agent.progress = lambda event, **data: events.append((event, data))
    asyncio.run(agent.execute(PipelineState(research_topic="t")))
    assert [e for e, _ in events] == ["attempt_started", "attempt_finished", "fixing", "attempt_started", "attempt_finished"]
    assert events[1][1] == {"attempt": 1, "status": "timeout", "seconds": 300.0, "downloading": True}
    assert events[2][1] == {"attempt": 1, "kind": "timeout"}
    shown = [progress_log(e, d) for e, d in events]
    assert shown[1] == ("Intento 1: tiempo agotado tras 300s durante la descarga de datos (el siguiente intento la "
                        "reanuda)", "warning")
    assert shown[2] == ("Intento 1: se agotó el tiempo → el depurador prepara el intento 2", "warning")
    assert shown[4] == ("Intento 2: el script terminó en 12s", "success")


def test_problem_kind_names_the_check_that_asked_for_a_fix():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus

    agent = EngineerAgent()
    agent._asked_for_real_data = agent._asked_for_sane_metrics = agent._asked_for_seeds = False
    agent._asked_for_distinct_methods = False
    ok = ExecutionResult(status=ExecutionStatus.SUCCESS,
                         stdout=_seeds(acc_proposed=0.8, acc_baseline=0.8) + 'RESULTS_JSON: {"acc_proposed": 0.8, "acc_baseline": 0.8}')
    before = agent._asked_flags()
    assert agent._problem(ok) and agent._problem_kind(ok, before) == "identical_methods"
    failed = ExecutionResult(status=ExecutionStatus.FAILED, stderr="KeyError")
    assert agent._problem_kind(failed, agent._asked_flags()) == "failed"


def test_printed_results_left_out_of_results_json_are_kept():
    """A real run printed a Random Forest that beat the proposed method but left it out of RESULTS_JSON."""
    from kiwis.agents.data_analyst_agent import hypothesis_outcome
    from kiwis.agents.engineer_agent import EngineerAgent
    out = ("Proposed MAE: 0.4870\nBaseline (Linear Regression) MAE: 0.6465\nBaseline (Random Forest) MAE: 0.4865\n"
           "epoch 3 loss: 0.9\n"
           "RESULTS_JSON: {'test_mae_proposed': 0.4870088873468792, 'test_mae_baseline': np.float64(0.6465421518113129)}")
    metrics = EngineerAgent._extract_metrics(out)
    assert metrics == {"test_mae_proposed": 0.4870088873468792, "test_mae_baseline": 0.6465421518113129,
                       "Baseline_Random_Forest_MAE": 0.4865}  # duplicates and other kinds (loss) are not added
    assert hypothesis_outcome(metrics)["verdict"] == "not_supported"


def test_data_source_identified_from_printed_columns():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.dataset_discovery import DatasetCandidate
    engineer = EngineerAgent()
    engineer._candidates = [
        DatasetCandidate(source="huggingface", name="lab/esol (esol.csv)", load="", url="https://hf/esol.csv",
                         columns=["smiles", "Compound ID", "measured log solubility"]),
        DatasetCandidate(source="huggingface", name="lab/two", load="", url="https://hf/two.csv", columns=["SMILES", "label"])]
    out = "Dataset shape: (1128, 3)\nColumns: ['smiles', 'Compound ID', 'measured log solubility']\nmae: 0.5"
    assert engineer._data_sources(out)[0].startswith("lab/esol (esol.csv) https://hf/esol.csv (identified from")
    assert engineer._data_sources("DATA_SOURCE: synthetic\n" + out) == ["synthetic"]  # the script's own line wins
    assert engineer._data_sources("columns: smiles, label") == []  # two loose words are not evidence
    assert engineer._data_sources("['SMILES', 'label']")[0].startswith("lab/two")  # exact list repr is


def test_truncated_and_looping_writer_reply_is_recovered():
    """A real writer reply hit the token limit inside a loop: the JSON never closed and one paragraph repeated."""
    from kiwis.agents.parsing import clean_repetition, extract_json, normalize_paper
    loop = "The evaluation will provide insights into the method.\n\n"
    reply = ('Here is the paper:\n```json\n{"title": "T: A Proposal", "abstract": "We propose X.", "sections": '
             '{"introduction": "GNNs matter.\\n\\n' + loop.replace("\n", "\\n") * 30 + 'The proposed method will be ev')
    paper = normalize_paper(extract_json(reply))
    assert paper["title"] == "T: A Proposal" and paper["abstract"] == "We propose X."
    assert paper["sections"]["introduction"] == "GNNs matter.\n\nThe evaluation will provide insights into the method."
    assert extract_json('{"a": 1, "b": "x') == {"a": 1, "b": "x"} and extract_json('{"a": 1, "b":') == {"a": 1}
    assert extract_json("no json here") is None
    assert clean_repetition("Ends with LaTeX. \\end{itemize}") == "Ends with LaTeX. \\end{itemize}"


def test_a_broken_improvement_does_not_lose_a_working_run():
    """A real run: the script worked, the request for seeds produced one that imported `requests` and failed."""
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    from kiwis.orchestrator.pipeline import PipelineState

    class Box:
        network_enabled = False

        def __init__(self):
            self.runs = 0

        async def execute_python(self, code, filename="experiment.py"):
            self.runs += 1
            if self.runs == 1:
                return ExecutionResult(status=ExecutionStatus.SUCCESS, stdout='RESULTS_JSON: {"mae_proposed": 0.5}')
            return ExecutionResult(status=ExecutionStatus.FAILED, stdout="", stderr="ModuleNotFoundError: requests")

    llm, box, state = _Coder(), Box(), PipelineState(research_topic="t")
    out = asyncio.run(EngineerAgent(llm_provider=llm, model_config=ModelConfig(model_name="m"), sandbox=box).execute(state))
    results = state.execution_results
    assert box.runs >= 2 and out.data["experiment_status"] == "completed_after_debug"
    assert results["metrics"] == {"mae_proposed": 0.5} and "kept_earlier_run" in results
    assert state.artifacts["experiment_code"] == "print('v1')\n"  # the code of the run that worked
    attempts = results["attempts"]  # every run is recorded for the dashboard; the first one is the one used
    assert len(attempts) == box.runs and attempts[0]["used"] and attempts[0]["problem"]
    assert attempts[-1]["status"] == "failed" and "requests" in attempts[-1]["stderr"] and not attempts[-1].get("used")
    assert all("SIMPLIFY" not in p for p in llm.prompts[:2])  # no "simplify" demand for a script that works
    assert "`requests` package is NOT installed" in EngineerAgent(sandbox=type("N", (), {"network_enabled": True})()).system_prompt()


def test_known_errors_get_a_concrete_fix_hint():
    """Real runs repeated these errors for every attempt until the hint was in the prompt."""
    from kiwis.agents.engineer_agent import error_hints
    assert "LabelEncoder" in error_hints("ValueError: pos_label=1 is not a valid label. It should be one of ['bad' 'good']")[0]
    assert "OrdinalEncoder" in error_hints("ValueError: could not convert string to float: 'r__I'")[0]
    assert "subsample" in error_hints("Killed: the container exceeded its 2048 MB memory limit.")[0]
    assert "dropna" in error_hints("ValueError: Shape of passed values is (50000, 174), indices imply (50000, 192)")[0]
    assert "binary" in error_hints("ValueError: The least populated class in y has only 1 member, which is too few.")[0]
    # the census run hit this twice in a row after encoding the string columns
    assert "most_frequent" in error_hints("ValueError: Input X contains NaN.\nHistGradientBoostingClassifier ...")[0]
    empty = "ValueError: Found array with 0 sample(s) (shape=(0, 41)) while a minimum of 1 is required by LocalOutlierFactor."
    assert "'normal.'" in error_hints(empty)[0] and "value_counts" in error_hints(empty)[0]
    assert error_hints("ZeroDivisionError: division by zero") == []


def test_implausible_metrics_are_flagged():
    """Real run: anomaly detectors with AUC 0.29 and 0.05 (score sign inverted) and 1.0 (label leaked)."""
    from kiwis.agents.engineer_agent import implausible_metrics
    issues = implausible_metrics({"test_auc_roc_proposed": 0.2894, "test_auc_roc_baseline_oc_svm": 1.0,
                                  "test_auc_baseline_lof": 0.62, "test_mae_proposed": 1.0, "test_f1_rf": 0.93})
    assert len(issues) == 2 and "NEGATED" in issues[0] and "derived from it" in issues[1]
    assert implausible_metrics({"test_accuracy_proposed": 0.97, "test_auc_proposed": 0.45}) == []


def test_encoder_errors_get_the_exact_fix():
    """Intrusion run of 2026-12-15: the fixes oscillated between unknown test categories and
    OrdinalEncoder(handle_unknown='ignore'), which does not exist, for all four attempts."""
    from kiwis.agents.engineer_agent import error_hints
    for error in ("ValueError: Found unknown categories ['efs', 'pop_2'] in column 1 during transform",
                  "InvalidParameterError: The 'handle_unknown' parameter of OrdinalEncoder must be a str among "
                  "{'use_encoded_value', 'error'}. Got 'ignore' instead."):
        assert any("unknown_value=-1" in h and "does NOT accept" in h for h in error_hints(error))


def test_majority_averages_and_constant_methods():
    """Fraud run of 2026-12-15: weighted F1 0.997 for a baseline that always predicted "no fraud", the same value in
    every seed while the proposed method varied."""
    from kiwis.agents.engineer_agent import constant_methods, majority_averages
    code = ("f1 = f1_score(y_test, y_pred, average='weighted')\n"
            "p, r, f, _ = precision_recall_fscore_support(y_test, model.predict(X_test), average=\"micro\")\n"
            "ok = f1_score(y_test, y_pred, average='macro'); ok2 = f1_score(y_test, y_pred)")
    assert majority_averages(code) == ["average='micro'", "average='weighted'"]
    assert majority_averages("f1_score(y, p)") == []
    runs = [{"test_f1_proposed": v, "test_f1_baseline": 0.997} for v in (0.9984, 0.9982, 0.9986, 0.9992, 0.9982)]
    assert constant_methods(runs) == ["test_f1_baseline"]
    assert constant_methods([{"a": 1.0, "b": 2.0}] * 5) == []  # nothing varies: the seeds check handles that
    assert constant_methods(runs[:2]) == []


def test_engineer_asks_for_class_metrics_and_seeded_methods():
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    agent = EngineerAgent()
    agent._asked_for_distinct_methods, agent._asked_for_seeds = 0, False
    agent._asked_for_sane_metrics = agent._asked_for_class_metrics = agent._asked_for_seeded_methods = False
    agent._asked_for_real_data = False  # offline agent (no sandbox): no real-data request anyway
    stdout = "".join(f'SEED_RESULTS: {{"seed": {i}, "test_f1_proposed": {0.8 + i / 100}, "test_f1_baseline": 0.5}}\n'
                     for i in range(5)) + 'RESULTS_JSON: {"test_f1_proposed": 0.82, "test_f1_baseline": 0.5}'
    ok = ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=stdout)
    code = "f1_score(y_test, pred, average='weighted')"
    first = agent._problem(ok, code)
    assert "average='weighted'" in first and "average='binary'" in first
    second = agent._problem(ok, code)
    assert "test_f1_baseline got exactly the same value in every seed" in second and "np.unique(y_pred)" in second
    assert agent._problem(ok, code) is None  # each asked once


def test_accuracy_only_and_split_mismatch_hints():
    """Fraud run of 2026-12-15 reported only accuracy (0.9988 with 0.17 % fraud); the intrusion run compared y_test
    (200) with predictions on X_train (600) in all four attempts."""
    from kiwis.agents.engineer_agent import EngineerAgent, accuracy_only, error_hints
    from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus
    assert accuracy_only({"test_accuracy_proposed": 0.9988, "test_accuracy_baseline_rf": 0.9987})
    assert not accuracy_only({"test_accuracy_proposed": 0.99, "test_f1_proposed": 0.8})
    assert not accuracy_only({"test_mae_proposed": 0.4})
    agent = EngineerAgent()
    agent._asked_for_class_metrics = False
    stdout = 'RESULTS_JSON: {"test_accuracy_proposed": 0.9988, "test_accuracy_baseline_rf": 0.9987}'
    problem = agent._averaging_problem("", ExecutionResult(status=ExecutionStatus.SUCCESS, stdout=stdout))
    assert "reports only accuracy" in problem and "test_f1_proposed" in problem
    hints = error_hints("ValueError: Found input variables with inconsistent numbers of samples: [200, 600]")
    assert any("SAME split" in h for h in hints)
    hints = error_hints("TypeError: BaggingClassifier.__init__() got an unexpected keyword argument 'base_estimator'")
    assert any("estimator=" in h for h in hints)
