"""Reproducibility: record what an experiment depended on, and re-run it to check that its results hold.

Every run gets a manifest (``manifest.json``): the Kiwis version and git commit, the model behind each agent, the
sandbox settings, the SHA-256 of the experiment script, the seeds, the data it used (with the hashes of the files it
downloaded into ``./data/``), the Python / library versions where it ran, and the resulting metrics.

``reproduce()`` runs the very same script again in a fresh sandbox and compares the new metrics with the recorded
ones, metric by metric: identical, within the seed-to-seed noise of the original run, or different. It also says
whether the hypothesis verdict is unchanged and whether the data files or the library versions differ, which is
usually why a result moves (a dataset updated upstream, another scikit-learn release).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

MANIFEST_VERSION = 1
PACKAGES = ("numpy", "pandas", "scipy", "sklearn", "matplotlib")
MAX_DATA_FILES = 50

# Runs inside the sandbox (stdlib only) and prints one line with the environment.
PROBE_CODE = (
    "import json, platform, sys\n"
    "v = {}\n"
    f"for m in {PACKAGES!r}:\n"
    "    try:\n"
    "        v[m] = __import__(m).__version__\n"
    "    except Exception:\n"
    "        v[m] = None\n"
    "print('KIWIS_ENV: ' + json.dumps({'python': sys.version.split()[0], 'platform': platform.platform(), "
    "'packages': v}))\n"
)


def parse_probe(stdout: str) -> dict:
    """The environment printed by ``PROBE_CODE`` ({} if absent)."""
    for line in (stdout or "").splitlines():
        if line.startswith("KIWIS_ENV: "):
            try:
                return json.loads(line[len("KIWIS_ENV: "):])
            except json.JSONDecodeError:
                return {}
    return {}


def local_environment() -> dict:
    """The environment of this interpreter (the isolated sandbox runs scripts with it)."""
    from importlib.util import find_spec
    packages = {}
    for name in PACKAGES:
        if find_spec(name) is None:
            packages[name] = None
            continue
        try:
            packages[name] = __import__(name).__version__
        except Exception:  # noqa: BLE001
            packages[name] = None
    return {"python": sys.version.split()[0], "platform": platform.platform(), "packages": packages}


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def data_files(work_dir: Optional[str]) -> list[dict]:
    """``{path, bytes, sha256}`` of the files the script saved under ``<work_dir>/data/`` (its downloads)."""
    if not work_dir:
        return []
    root = Path(work_dir) / "data"
    if not root.is_dir():
        return []
    files = sorted(p for p in root.rglob("*") if p.is_file())[:MAX_DATA_FILES]
    out = []
    for p in files:
        try:
            out.append({"path": str(p.relative_to(work_dir)), "bytes": p.stat().st_size, "sha256": sha256_file(p)})
        except OSError:
            continue
    return out


def seeds_of(runs: list[dict]) -> list:
    """The seeds of the per-seed results, in order (their position when a line has no ``seed``)."""
    return [r.get("seed", i) for i, r in enumerate(runs or [])]


async def experiment_record(code: str, results: dict, sandbox) -> dict:
    """What the engineer stores next to the results: script hash, seeds, sandbox, environment and data files."""
    env = {}
    try:
        env = await sandbox.environment() if hasattr(sandbox, "environment") else {}
    except Exception:  # noqa: BLE001 - best effort
        env = {}
    return {
        "code_sha256": sha256_text(code),
        "seeds": seeds_of(results.get("per_seed") or []),
        "sandbox": {"kind": getattr(sandbox, "kind", "unknown"), "network": bool(getattr(sandbox, "network_enabled", False))},
        "environment": env or {},
        "data_files": data_files(getattr(sandbox, "work_dir", None)),
    }


def experiment_code(state) -> Optional[str]:
    """The script whose results were reported: the attempt marked ``used``, else the saved experiment code."""
    results = state.execution_results or {}
    used = next((a for a in results.get("attempts") or [] if a.get("used") and a.get("code")), None)
    return used["code"] if used else (state.artifacts or {}).get("experiment_code")


# ---------------------------------------------------------------------------------------------- manifest

def _git_commit() -> dict:
    """Commit of the Kiwis checkout and whether it had local changes ({} outside a git checkout)."""
    here = Path(__file__).resolve().parent
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True, timeout=5)
        if commit.returncode != 0:
            return {}
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=here,
                               capture_output=True, text=True, timeout=5)
        return {"commit": commit.stdout.strip(), "dirty": bool(dirty.stdout.strip())}
    except (OSError, subprocess.SubprocessError):
        return {}


def build_manifest(state, settings) -> dict:
    """The reproducibility manifest of a run, from its final state and the settings it ran with."""
    from .. import __version__
    from ..config.agents import AgentRole
    from ..models.factory import infer_provider_name
    from ..papers.dataset_check import used_candidate, used_dataset

    results = state.execution_results or {}
    record = results.get("reproducibility") or {}
    models = {}
    for role in AgentRole:
        cfg = settings.agents.get_agent(role)
        models[role.value] = {"provider": cfg.provider or infer_provider_name(cfg.model), "model": cfg.model,
                              "temperature": cfg.temperature, "max_tokens": cfg.max_tokens}
    sb = settings.sandbox
    code = experiment_code(state)
    # A run from before the engineer kept a reproducibility record: the manifest is rebuilt from its results, so
    # today's Kiwis version and commit would be wrong; leave them out and say so.
    reconstructed = bool(code) and not record
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kiwis": {} if reconstructed else {"version": __version__, **_git_commit()},
        "reconstructed": reconstructed,
        "research_topic": state.research_topic,
        "hypothesis": state.hypothesis,
        "models": {} if reconstructed else models,  # today's configuration is not necessarily the run's
        "sandbox": {
            **({} if reconstructed else {"mode": sb.mode, "timeout_seconds": sb.timeout_seconds, "memory_mb": sb.memory_mb,
                                         "network_isolated": sb.network_isolated, "dataset_discovery": sb.dataset_discovery}),
            # runs recorded before the reproducibility record still know whether they had network access
            "used": record.get("sandbox") or ({"network": results["network"]} if "network" in results else {})},
        "experiment": {
            "status": results.get("status"),
            "code_file": "experiment.py",
            "code_sha256": record.get("code_sha256") or (sha256_text(code) if code else None),
            "seeds": record.get("seeds") or seeds_of(results.get("per_seed") or []),
            "data_sources": results.get("data_sources") or [],
            "dataset": used_candidate(results) or used_dataset(results),
            "data_files": record.get("data_files") or [],
            "environment": record.get("environment") or {},
            "metrics": results.get("metrics") or {},
            "metric_stats": results.get("metric_stats") or {},
        },
    }
    return manifest


def write_manifest(state, settings, out_dir: Path) -> Optional[Path]:
    """Write ``manifest.json`` and ``experiment.py`` (the script that produced the results) to ``out_dir``.
    Nothing is written before the experiment phase has run. Never raises."""
    try:
        if not (state.execution_results or {}).get("status"):
            return None
        out_dir = Path(out_dir)
        code = experiment_code(state)
        if code:
            (out_dir / "experiment.py").write_text(code)
        path = out_dir / "manifest.json"
        manifest = build_manifest(state, settings)
        if path.exists():  # keep the manifest of the run itself (its commit and date) unless the experiment changed
            try:
                old = json.loads(path.read_text()).get("experiment") or {}
                new = manifest["experiment"]
                if old.get("code_sha256") == new["code_sha256"] and old.get("status") == new["status"]:
                    return path
            except (OSError, json.JSONDecodeError):
                pass
        path.write_text(json.dumps(manifest, indent=2, default=str))
        return path
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("Could not write the reproducibility manifest")
        return None


# ---------------------------------------------------------------------------------------------- comparison

def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


def compare_metrics(original: dict, stats: dict, reproduced: dict, obsolete: frozenset = frozenset()) -> dict:
    """Metric-by-metric comparison of a re-run with the original run.

    Status per metric: ``identical``; ``within_noise`` (the difference is at most the original seed-to-seed standard
    deviation, or below 1e-6 relative); ``different``; ``missing`` (not reported by the re-run); ``new`` (only in
    the re-run); ``obsolete`` (in ``obsolete``: recorded by an older Kiwis, see ``obsolete_metrics``; not counted).
    Overall: ``identical``, ``consistent`` (identical or within noise), or ``different``.
    """
    from ..agents.statistics import is_run_setting
    rows = []
    for name in sorted(n for n in set(original) | set(reproduced) if not is_run_setting(n)):
        a, b = original.get(name), reproduced.get(name)
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)  # noqa: E731
        if not num(a) and num(b):
            rows.append({"metric": name, "original": None, "reproduced": b, "diff": None, "status": "new"})
            continue
        if num(a) and not num(b):
            status = "obsolete" if name in obsolete else "missing"
            rows.append({"metric": name, "original": a, "reproduced": None, "diff": None, "status": status})
            continue
        if not (num(a) and num(b)):
            continue
        diff = b - a
        std = (stats.get(name) or {}).get("std") or 0.0
        if _close(a, b):
            status = "identical"
        elif abs(diff) <= max(std, 1e-6 * max(1.0, abs(a))):
            status = "within_noise"
        else:
            status = "different"
        rows.append({"metric": name, "original": a, "reproduced": b, "diff": diff, "std": std or None,
                     "status": status})
    statuses = {r["status"] for r in rows if r["status"] not in ("new", "obsolete")}
    if not statuses or statuses & {"different", "missing"}:  # nothing comparable counts as not reproduced
        overall = "different"
    elif statuses <= {"identical"}:
        overall = "identical"
    else:
        overall = "consistent"
    return {"overall": overall, "metrics": rows}


def environment_changes(before: dict, after: dict) -> list[dict]:
    """``{what, original, reproduced}`` for the Python version, image and each library version that differ."""
    if not before or not after:
        return []
    changes = []
    for key in ("python", "image"):
        if before.get(key) != after.get(key) and (before.get(key) or after.get(key)):
            changes.append({"what": key, "original": before.get(key), "reproduced": after.get(key)})
    b_pk, a_pk = before.get("packages") or {}, after.get("packages") or {}
    for name in sorted(set(b_pk) | set(a_pk)):
        if b_pk.get(name) != a_pk.get(name):
            changes.append({"what": name, "original": b_pk.get(name), "reproduced": a_pk.get(name)})
    return changes


def data_changes(before: list[dict], after: list[dict]) -> list[dict]:
    """Downloaded files whose content differs, or that only one of the runs has."""
    b = {f["path"]: f["sha256"] for f in before or []}
    a = {f["path"]: f["sha256"] for f in after or []}
    out = []
    for path in sorted(set(b) | set(a)):
        if b.get(path) != a.get(path):
            out.append({"path": path, "change": "added" if path not in b else "removed" if path not in a else "modified"})
    return out


def obsolete_metrics(results: dict) -> frozenset:
    """Recorded metrics that the current parser does not take from the original output either.

    Older Kiwis versions also recorded loose printed lines ("Proposed MAE: 0.4956", the value of the last seed) next to
    the means over the seeds. A re-run cannot produce them, but that is a change in Kiwis, not in the experiment, so
    they must not count as "not reproduced". Empty when the saved output cannot be re-parsed (e.g. it was truncated
    before the metric lines).
    """
    from ..agents.engineer_agent import parse_run_metrics
    recorded = set(results.get("metrics") or {})
    if not recorded or not (results.get("stdout") or "").strip():
        return frozenset()
    parsed, runs, _ = parse_run_metrics(results["stdout"])
    reparsed = set(parsed)
    if results.get("per_seed") and not runs:  # the saved output lost its SEED_RESULTS lines: cannot tell
        return frozenset()
    if not reparsed or not reparsed <= recorded:
        return frozenset()
    return frozenset(recorded - reparsed)


# ---------------------------------------------------------------------------------------------- re-run

def _sandbox_settings(settings, network: bool):
    s = settings.model_copy(deep=True)
    s.sandbox.network_isolated = not network
    return s


async def reproduce(state, settings, out_dir: Path) -> dict:
    """Re-run the experiment of ``state`` in a fresh sandbox under ``out_dir`` and compare it with the original.

    The sandbox follows ``settings.sandbox`` (Docker or isolated) with the network access the original run had.
    The report is also written to ``<out_dir>/reproduction.json``.
    """
    from ..agents.data_analyst_agent import hypothesis_outcome
    from ..agents.engineer_agent import parse_run_metrics
    from .factory import make_sandbox

    results = state.execution_results or {}
    code = experiment_code(state)
    if not code:
        raise ValueError("This run has no experiment script to reproduce.")
    record = results.get("reproducibility") or {}
    network = bool(results.get("network", record.get("sandbox", {}).get("network", False)))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    sandbox = make_sandbox(_sandbox_settings(settings, network), out_dir)
    started = time.monotonic()
    result = await sandbox.execute_python(code, filename="experiment.py")
    ok = result.status.name == "SUCCESS"
    metrics, runs, stats = parse_run_metrics(result.stdout) if ok else ({}, [], {})
    after = await experiment_record(code, {"per_seed": runs}, sandbox)

    obsolete = obsolete_metrics(results)
    recorded = {k: v for k, v in (results.get("metrics") or {}).items() if k not in obsolete}
    original_outcome = hypothesis_outcome(recorded, state.hypothesis or "", results.get("per_seed"))
    new_outcome = hypothesis_outcome(metrics, state.hypothesis or "", runs) if metrics else None
    comparison = compare_metrics(results.get("metrics") or {}, results.get("metric_stats") or {}, metrics, obsolete) \
        if ok else {"overall": "failed", "metrics": []}
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "seconds": round(time.monotonic() - started, 1),
        "status": "success" if ok else result.status.name.lower(),
        "code_sha256": after["code_sha256"],
        "sandbox": after["sandbox"],
        "overall": comparison["overall"],
        "metrics": comparison["metrics"],
        "verdict": {"original": (original_outcome or {}).get("verdict"), "reproduced": (new_outcome or {}).get("verdict")},
        "obsolete_metrics": sorted(obsolete),
        "environment": after["environment"],
        "environment_changes": environment_changes(record.get("environment") or {}, after["environment"]),
        # without a record of the original files (runs before this feature) there is nothing to compare
        "data_changes": data_changes(record.get("data_files") or [], after["data_files"]) if record else [],
        "seeds": after["seeds"],
        "stdout": (result.stdout or "")[-3000:],
        "stderr": (result.stderr or result.error_traceback or "")[-3000:],
    }
    (out_dir / "reproduction.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def list_reproductions(run_dir: Path) -> list[dict]:
    """The reproduction reports of a run, newest first (``<run_dir>/reproductions/<stamp>/reproduction.json``)."""
    out = []
    for p in sorted(Path(run_dir).glob("reproductions/*/reproduction.json"), reverse=True):
        try:
            out.append({"id": p.parent.name, **json.loads(p.read_text())})
        except (OSError, json.JSONDecodeError):
            continue
    return out


def new_reproduction_dir(run_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = Path(run_dir) / "reproductions" / stamp
    n = 1
    while path.exists():
        n += 1
        path = Path(run_dir) / "reproductions" / f"{stamp}-{n}"
    return path


def format_report(report: dict) -> str:
    """Human-readable summary for the CLI."""
    label = {"identical": "REPRODUCED (identical results)", "consistent": "REPRODUCED (within seed noise)",
             "different": "NOT REPRODUCED (results differ)", "failed": "FAILED (the re-run did not complete)"}
    lines = [f"{label.get(report['overall'], report['overall'])}  [{report['seconds']}s, {report['sandbox'].get('kind')}"
             f"{', network' if report['sandbox'].get('network') else ''}]"]
    for m in report["metrics"]:
        fmt = lambda v: "—" if v is None else f"{v:.6g}"  # noqa: E731
        lines.append(f"  {m['status']:<13} {m['metric']}: {fmt(m['original'])} -> {fmt(m['reproduced'])}")
    v = report["verdict"]
    if v.get("original") or v.get("reproduced"):
        same = "same" if v["original"] == v["reproduced"] else "CHANGED"
        lines.append(f"  hypothesis verdict: {v['original']} -> {v['reproduced']} ({same})")
    for c in report["environment_changes"]:
        lines.append(f"  environment: {c['what']} {c['original']} -> {c['reproduced']}")
    for c in report["data_changes"]:
        lines.append(f"  data: {c['path']} {c['change']}")
    if report.get("obsolete_metrics"):
        lines.append("  note: " + ", ".join(report["obsolete_metrics"]) + " were recorded by an older Kiwis version (not "
                     "taken from the output any more) and are not compared; the original verdict is recomputed without them")
    if report["status"] != "success" and report["stderr"]:
        lines.append("  error: " + report["stderr"].strip().splitlines()[-1][:300])
    return "\n".join(lines)
