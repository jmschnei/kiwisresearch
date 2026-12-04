"""Reproducibility: the manifest of a run, and re-running its experiment to compare the results."""

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from kiwis.config.settings import Settings
from kiwis.execution.reproducibility import (build_manifest, compare_metrics, data_changes, data_files,
                                             environment_changes, experiment_code, format_report, list_reproductions,
                                             new_reproduction_dir, parse_probe, PROBE_CODE, reproduce, write_manifest)
from kiwis.orchestrator.pipeline import PipelineState

# A deterministic experiment: 3 seeds, a proposed method better than the baseline, a downloaded data file.
SCRIPT = """import json, os
os.makedirs("data", exist_ok=True)
open("data/train.csv", "w").write("x,y\\n1,2\\n")
print("DATA_SOURCE: toy data")
for seed in range(3):
    print("SEED_RESULTS: " + json.dumps({"seed": seed, "test_mae_proposed": 0.40 + seed / 100,
                                         "test_mae_baseline": 0.50 + seed / 100}))
print("RESULTS_JSON: " + json.dumps({"test_mae_proposed": 0.41, "test_mae_baseline": 0.51}))
"""
HYP = "The proposed model achieves lower MAE than the baseline on toy data"


def isolated_settings() -> Settings:
    s = Settings.default()
    s.sandbox.mode = "isolated"
    return s


def finished_state(metrics=None, code=SCRIPT) -> PipelineState:
    runs = [{"seed": s, "test_mae_proposed": 0.40 + s / 100, "test_mae_baseline": 0.50 + s / 100} for s in range(3)]
    stats = {"test_mae_proposed": {"mean": 0.41, "std": 0.01, "n": 3},
             "test_mae_baseline": {"mean": 0.51, "std": 0.01, "n": 3}}
    return PipelineState(
        research_topic="toy", hypothesis=HYP,
        execution_results={
            "status": "success", "network": False, "data_sources": ["toy data"], "per_seed": runs,
            "metric_stats": stats,
            "metrics": metrics or {"test_mae_proposed": 0.41, "test_mae_baseline": 0.51},
            "attempts": [{"attempt": 1, "code": "print('broken')", "status": "failed"},
                         {"attempt": 2, "code": code, "status": "success", "used": True}],
            "reproducibility": {"code_sha256": "x", "seeds": [0, 1, 2],
                                "sandbox": {"kind": "isolated", "network": False},
                                "environment": {"python": "3.11.0", "packages": {"numpy": "1.0"}},
                                "data_files": [{"path": "data/train.csv", "bytes": 9, "sha256": "old"}]},
        },
        artifacts={"experiment_code": code},
    )


def test_compare_metrics_classifies_each_metric_and_the_whole_run():
    stats = {"a": {"std": 0.01}}
    same = compare_metrics({"a": 0.5, "b": 1.0}, stats, {"a": 0.5, "b": 1.0})
    assert same["overall"] == "identical" and {m["status"] for m in same["metrics"]} == {"identical"}
    noisy = compare_metrics({"a": 0.5}, stats, {"a": 0.505})
    assert noisy["overall"] == "consistent" and noisy["metrics"][0]["status"] == "within_noise"
    moved = compare_metrics({"a": 0.5}, stats, {"a": 0.6})
    assert moved["overall"] == "different" and moved["metrics"][0]["diff"] == pytest.approx(0.1)
    gone = compare_metrics({"a": 0.5, "b": 1.0}, stats, {"a": 0.5, "c": 2.0})
    assert gone["overall"] == "different"
    assert {m["metric"]: m["status"] for m in gone["metrics"]} == {"a": "identical", "b": "missing", "c": "new"}
    assert compare_metrics({}, {}, {"a": 1.0})["overall"] == "different"  # nothing to compare with
    seeded = compare_metrics({"seed": 4, "a": 0.5}, stats, {"seed": 2, "a": 0.5})  # the seed is no result
    assert seeded["overall"] == "identical" and [m["metric"] for m in seeded["metrics"]] == ["a"]


def test_environment_and_data_changes():
    before = {"python": "3.11.0", "packages": {"numpy": "1.0", "sklearn": "1.4"}}
    after = {"python": "3.11.0", "packages": {"numpy": "1.0", "sklearn": "1.5"}}
    assert environment_changes(before, after) == [{"what": "sklearn", "original": "1.4", "reproduced": "1.5"}]
    assert environment_changes({}, after) == []  # nothing recorded: nothing to compare
    old = [{"path": "data/a.csv", "sha256": "1"}, {"path": "data/b.csv", "sha256": "2"}]
    new = [{"path": "data/a.csv", "sha256": "9"}, {"path": "data/c.csv", "sha256": "3"}]
    assert data_changes(old, new) == [{"path": "data/a.csv", "change": "modified"},
                                      {"path": "data/b.csv", "change": "removed"},
                                      {"path": "data/c.csv", "change": "added"}]


def test_probe_reports_the_environment():
    import subprocess
    out = subprocess.run([sys.executable, "-c", PROBE_CODE], capture_output=True, text=True).stdout
    env = parse_probe(out)
    assert env["python"] == sys.version.split()[0] and "numpy" in env["packages"]
    assert parse_probe("no probe here") == {}


def test_data_files_hashes_the_downloads(tmp_path):
    (tmp_path / "data" / "sub").mkdir(parents=True)
    (tmp_path / "data" / "sub" / "x.csv").write_text("a,b\n")
    (tmp_path / "experiment.py").write_text("print(1)")  # not a download
    files = data_files(str(tmp_path))
    assert [f["path"] for f in files] == ["data/sub/x.csv"] and files[0]["bytes"] == 4 and len(files[0]["sha256"]) == 64
    assert data_files(None) == [] and data_files(str(tmp_path / "missing")) == []


def test_manifest_records_models_sandbox_code_and_results(tmp_path):
    state = finished_state()
    assert experiment_code(state) == SCRIPT  # the attempt whose results were reported, not the first one
    path = write_manifest(state, isolated_settings(), tmp_path)
    m = json.loads(path.read_text())
    assert (tmp_path / "experiment.py").read_text() == SCRIPT
    assert m["manifest_version"] == 1 and m["kiwis"]["version"]
    assert m["models"]["engineer"]["model"] and m["models"]["reviewer"]["temperature"] == 0.1
    assert m["sandbox"]["mode"] == "isolated" and m["sandbox"]["used"] == {"kind": "isolated", "network": False}
    e = m["experiment"]
    assert e["seeds"] == [0, 1, 2] and e["metrics"]["test_mae_proposed"] == 0.41
    assert e["environment"]["python"] == "3.11.0" and e["data_files"][0]["path"] == "data/train.csv"
    # nothing is written before the experiment has run
    assert write_manifest(PipelineState(research_topic="t"), isolated_settings(), tmp_path / "x") is None


def test_reproduce_reruns_the_script_and_compares(tmp_path):
    report = asyncio.run(reproduce(finished_state(), isolated_settings(), new_reproduction_dir(tmp_path)))
    assert report["status"] == "success" and report["overall"] == "identical"
    assert report["verdict"] == {"original": report["verdict"]["reproduced"], "reproduced": report["verdict"]["reproduced"]}
    assert report["seeds"] == [0, 1, 2] and report["sandbox"]["kind"] == "isolated"
    assert report["data_changes"] == [{"path": "data/train.csv", "change": "modified"}]  # recorded hash was "old"
    assert any(c["what"] == "numpy" for c in report["environment_changes"])  # recorded numpy "1.0"
    assert "REPRODUCED (identical results)" in format_report(report)
    (saved,) = list_reproductions(tmp_path)
    assert saved["overall"] == "identical" and saved["id"]

    # results that the script does not produce again are reported as not reproduced
    other = finished_state(metrics={"test_mae_proposed": 0.30, "test_mae_baseline": 0.51})
    report = asyncio.run(reproduce(other, isolated_settings(), new_reproduction_dir(tmp_path)))
    assert report["overall"] == "different" and "NOT REPRODUCED" in format_report(report)
    assert len(list_reproductions(tmp_path)) == 2


def test_reproduce_reports_a_failing_script(tmp_path):
    state = finished_state(code="raise SystemExit('dataset gone')")
    report = asyncio.run(reproduce(state, isolated_settings(), new_reproduction_dir(tmp_path)))
    assert report["status"] == "failed" and report["overall"] == "failed" and "dataset gone" in report["stderr"]
    with pytest.raises(ValueError):
        asyncio.run(reproduce(PipelineState(), isolated_settings(), tmp_path / "r"))


def test_engineer_records_what_the_run_depended_on(tmp_path):
    from kiwis.agents.engineer_agent import EngineerAgent
    from kiwis.execution.isolated_sandbox import IsolatedSandbox

    class LLM:
        async def chat(self, messages, config):
            from kiwis.models.base import ChatMessage
            return ChatMessage("assistant", "```python\n" + SCRIPT + "```")

    state = PipelineState(research_topic="toy", hypothesis=HYP)
    sandbox = IsolatedSandbox(base_dir=str(tmp_path))
    asyncio.run(EngineerAgent(llm_provider=LLM(), sandbox=sandbox).execute(state))
    rec = state.execution_results["reproducibility"]
    assert rec["seeds"] == [0, 1, 2] and rec["sandbox"] == {"kind": "isolated", "network": False}
    assert rec["environment"]["python"] == sys.version.split()[0]
    assert rec["data_files"][0]["path"] == "data/train.csv" and len(rec["code_sha256"]) == 64


def test_cli_reproduce(tmp_path, capsys):
    from kiwis.cli import main
    run = tmp_path / "run"
    run.mkdir()
    (run / "state.json").write_text(json.dumps(finished_state().to_dict(), default=str))
    with pytest.raises(SystemExit) as exit_:
        main(["reproduce", str(run)])
    assert exit_.value.code == 0 and "REPRODUCED" in capsys.readouterr().out
    assert len(list_reproductions(run)) == 1
    with pytest.raises(SystemExit) as exit_:
        main(["reproduce", str(tmp_path / "nope")])
    assert "state.json" in str(exit_.value.code)


def test_api_reproduce_runs_in_the_background(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from test_api import launch, make_app, wait_for

    with TestClient(make_app(tmp_path, settings=isolated_settings())) as c:
        pid = launch(c)
        wait_for(c, pid)
        r = c.get(f"/api/v1/results/{pid}/reproducibility").json()["data"]
        assert r["manifest"] is None and r["reproductions"] == [] and not r["running"]

        job = c.app.state.manager.get(pid)
        job.restored_state = None
        fresh = finished_state()
        job.pipeline._state = fresh
        assert c.get(f"/api/v1/results/{pid}/reproducibility").json()["data"]["canReproduce"]

        assert c.post(f"/api/v1/results/{pid}/reproduce").status_code == 202
        end = time.time() + 30
        while time.time() < end:
            data = c.get(f"/api/v1/results/{pid}/reproducibility").json()["data"]
            if data["reproductions"] and not data["running"]:
                break
            time.sleep(0.1)
        assert data["reproductions"][0]["overall"] == "identical"
        assert data["manifest"]["experiment"]["seeds"] == [0, 1, 2]
        logs = c.get(f"/api/v1/pipelines/{pid}/logs").json()["data"]
        assert any("re-ejecutado" in str(l) for l in logs)

        missing = c.post("/api/v1/results/p-nope/reproduce")
        assert missing.status_code == 404


def test_metrics_recorded_by_an_older_kiwis_do_not_count_as_not_reproduced(tmp_path):
    """Before the seed handling was fixed, loose printed lines ("Proposed MAE: 0.39", last seed only) were recorded
    next to the means. The current parser drops them from the same output, so a re-run cannot produce them."""
    from kiwis.execution.reproducibility import obsolete_metrics
    stdout = "Proposed MAE: 0.39\n" + "\n".join(
        "SEED_RESULTS: " + json.dumps({"seed": s, "test_mae_proposed": 0.40 + s / 100, "test_mae_baseline": 0.50 + s / 100})
        for s in range(3))
    legacy = {"Proposed_MAE": 0.39, "test_mae_proposed": 0.41, "test_mae_baseline": 0.51}
    state = finished_state(metrics=legacy)
    state.execution_results["stdout"] = stdout
    assert obsolete_metrics(state.execution_results) == {"Proposed_MAE"}
    report = asyncio.run(reproduce(state, isolated_settings(), new_reproduction_dir(tmp_path)))
    assert report["overall"] == "identical" and report["obsolete_metrics"] == ["Proposed_MAE"]
    assert {m["metric"]: m["status"] for m in report["metrics"]}["Proposed_MAE"] == "obsolete"
    assert "older Kiwis" in format_report(report)
    # an output that cannot be re-parsed (truncated) marks nothing obsolete
    truncated = {"metrics": legacy, "per_seed": state.execution_results["per_seed"], "stdout": "Proposed MAE: 0.39\n"}
    assert obsolete_metrics(truncated) == frozenset()


def test_manifest_is_kept_until_the_experiment_changes(tmp_path):
    """Jobs are saved many times (each step, after a re-run): the manifest must keep the run's own commit and date."""
    state = finished_state()
    path = write_manifest(state, isolated_settings(), tmp_path)
    first = json.loads(path.read_text())["created_at"]
    time.sleep(0.01)
    write_manifest(state, isolated_settings(), tmp_path)
    assert json.loads(path.read_text())["created_at"] == first
    state.execution_results["reproducibility"]["code_sha256"] = "y"  # e.g. the experiment step was re-run
    write_manifest(state, isolated_settings(), tmp_path)
    assert json.loads(path.read_text())["created_at"] != first


def test_runs_recorded_before_this_feature(tmp_path):
    """No reproducibility record: nothing to compare the data with, but the network access of the run is known."""
    state = finished_state()
    del state.execution_results["reproducibility"]
    state.execution_results["network"] = True
    m = build_manifest(state, isolated_settings())
    assert m["reconstructed"] and m["kiwis"] == {} and m["models"] == {}  # today's values are not the run's
    assert m["sandbox"] == {"used": {"network": True}} and m["experiment"]["seeds"] == [0, 1, 2]
    assert not build_manifest(finished_state(), isolated_settings())["reconstructed"]
    state.execution_results["network"] = False
    report = asyncio.run(reproduce(state, isolated_settings(), new_reproduction_dir(tmp_path)))
    assert report["overall"] == "identical" and report["data_changes"] == [] and report["environment_changes"] == []
