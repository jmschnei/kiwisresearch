"""Tests for sandbox execution."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.execution.sandbox import ExecutionResult, ExecutionStatus


def test_execution_result_success():
    result = ExecutionResult(
        status=ExecutionStatus.SUCCESS,
        stdout="Training complete.",
        exit_code=0,
        execution_time_seconds=1.5,
    )
    assert result.status == ExecutionStatus.SUCCESS
    assert result.exit_code == 0


def test_execution_result_failed():
    result = ExecutionResult(
        status=ExecutionStatus.FAILED,
        stderr="RuntimeError: tensor size mismatch",
        exit_code=1,
    )
    assert result.status == ExecutionStatus.FAILED
    assert result.exit_code == 1


def test_execution_result_timeout():
    result = ExecutionResult(
        status=ExecutionStatus.TIMEOUT,
        execution_time_seconds=600.0,
    )
    assert result.status == ExecutionStatus.TIMEOUT


def test_isolated_sandbox_initialization():
    from kiwis.execution.isolated_sandbox import IsolatedSandbox
    sandbox = IsolatedSandbox()
    # Can't fully test without running, but verify instantiation
    assert sandbox._timeout == 600


def test_docker_sandbox_class_exists():
    from kiwis.execution.docker_sandbox import DockerSandbox
    sandbox = DockerSandbox()
    assert sandbox._image_name == "kiwis-sandbox:latest"


def test_make_sandbox_uses_docker_when_available_and_falls_back_otherwise(tmp_path, monkeypatch, caplog):
    import kiwis.execution.docker_sandbox as ds
    from kiwis.api.jobs import _make_sandbox
    from kiwis.config.settings import Settings
    from kiwis.execution.isolated_sandbox import IsolatedSandbox

    settings = Settings(sandbox={"mode": "docker", "memory_mb": 1024, "network_isolated": False, "timeout_seconds": 30})
    monkeypatch.setattr(ds, "docker_available", lambda *a, **k: True)
    sbx = _make_sandbox(settings, tmp_path)
    assert isinstance(sbx, ds.DockerSandbox) and sbx._memory_mb == 1024 and sbx._network is True and sbx._timeout == 30

    monkeypatch.setattr(ds, "docker_available", lambda *a, **k: False)
    with caplog.at_level("WARNING"):
        assert isinstance(_make_sandbox(settings, tmp_path), IsolatedSandbox)
    assert "does NOT isolate" in caplog.text

    assert isinstance(_make_sandbox(Settings(sandbox={"mode": "isolated"}), tmp_path), IsolatedSandbox)


def test_truncated_script_drops_its_cut_tail():
    """A real reply hit the token limit inside a final plot (``plt.savefig('model``); every fix was cut at the same
    place. The statements before the cut still form a runnable script."""
    from kiwis.agents.parsing import drop_truncated_tail, extract_code
    body = "".join(f"x{i} = {i}\n" for i in range(20)) + 'print("RESULTS_JSON: {}")\n'
    cut = body + "for b in [1, 2]:\n    print(b)\nplt.tight_layout()\nplt.savefig('model"
    code = extract_code("Here it is:\n```python\n" + cut)
    compile(code, "s", "exec")
    assert "RESULTS_JSON" in code and "savefig" not in code and "plt.tight_layout()" in code
    assert drop_truncated_tail("x = (\n" + body) == "x = (\n" + body  # cut too early: unchanged


def test_docker_workdir_files_are_made_writable(tmp_path):
    """docker cp keeps the host owner, and with all capabilities dropped the container could not overwrite a figure
    left by the previous run (PermissionError on savefig)."""
    import os
    import stat
    from kiwis.execution.docker_sandbox import _make_writable
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "c.csv").write_text("a")
    (tmp_path / "fig.png").write_text("x")
    os.chmod(tmp_path / "fig.png", 0o644)
    os.chmod(tmp_path / "data", 0o755)
    _make_writable(str(tmp_path))
    assert stat.S_IMODE(os.stat(tmp_path / "fig.png").st_mode) & 0o002
    assert stat.S_IMODE(os.stat(tmp_path / "data").st_mode) & 0o003 == 0o003


def test_truncated_paper_keeps_the_outer_object_and_drops_token_loops():
    """A real writer reply was cut inside a "\\hline \\hline ..." loop; the parser returned the inner "sections"
    object (no title: an "Untitled" paper) and the loop stayed in the text."""
    from kiwis.agents.parsing import clean_repetition, extract_json
    reply = ('Here it is:\n```json\n{"title": "T", "abstract": "A \\\\cite{x}.", "sections": {"intro": "I."}, '
             '"tables": [{"content": "\\\\begin{tabular} ' + "\\\\hline " * 300)
    data = extract_json(reply)
    assert data["title"] == "T" and data["sections"] == {"intro": "I."}
    assert clean_repetition("Table: \\hline \\hline \\hline \\hline \\hline \\hline end.") == "Table: \\hline end."
    assert clean_repetition("a & & & & & & b.") == "a & & & & & & b."


def test_isolated_sandbox_runs_with_a_relative_base_dir(tmp_path, monkeypatch):
    """`kiwis research` passes a relative run folder (output/runs/...): the script path must not be resolved twice."""
    import asyncio
    from kiwis.execution.isolated_sandbox import IsolatedSandbox
    monkeypatch.chdir(tmp_path)
    box = IsolatedSandbox(base_dir="output/runs/x/sandbox")
    result = asyncio.run(box.execute_python("print('ok')", filename="experiment.py"))
    assert result.status == ExecutionStatus.SUCCESS and result.stdout.strip() == "ok"
    assert box.work_dir == str(tmp_path / "output/runs/x/sandbox/work")


def test_isolated_timeout_keeps_what_was_printed(tmp_path):
    """The output printed before the time limit tells a slow download (nothing printed) from slow training."""
    import asyncio
    from kiwis.execution.isolated_sandbox import IsolatedSandbox
    from kiwis.execution.sandbox import ExecutionStatus
    code = "import sys, time\nprint('loading data...')\nprint('warn', file=sys.stderr)\ntime.sleep(30)\n"
    r = asyncio.run(IsolatedSandbox(base_dir=str(tmp_path), timeout=2).execute_python(code, "x.py"))
    assert r.status == ExecutionStatus.TIMEOUT and r.execution_time_seconds < 10
    assert r.stdout.strip() == "loading data..." and r.stderr.startswith("warn") and "timed out after 2s" in r.stderr
    ok = asyncio.run(IsolatedSandbox(base_dir=str(tmp_path), timeout=10).execute_python("print('x' * 200000)", "y.py"))
    assert ok.status == ExecutionStatus.SUCCESS and len(ok.stdout.strip()) == 200000
