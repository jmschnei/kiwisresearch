"""Serialization of backend state into the dashboard's DTO shapes."""

from __future__ import annotations

import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .catalog import PHASE_TABLE, ROLE_TO_UI_AGENT, UI_AGENTS
from ..orchestrator.review_loop import category_scores, round_summary, verdict_of
from .events import now_iso
from .jobs import Job, JobManager, format_elapsed, format_tokens

VERDICT_TO_CONSENSUS = {"accept": "accepted", "weak accept": "weak_accept", "borderline": "borderline",
                        "reject": "rejected"}
REVIEW_CATEGORIES = [
    ("methodology", "Metodología", "#3b82f6"),
    ("novelty", "Novedad", "#a855f7"),
    ("reproducibility", "Reproducibilidad", "#10b981"),
    ("writing", "Escritura", "#f97316"),
    ("ethics", "Ética", "#ef4444"),
]


def pipeline_view(job: Job) -> dict:
    req = job.request
    return {
        "id": job.id, "name": req.title, "description": req.hypothesis or req.title,
        "status": job.status, "progress": job.progress, "type": req.type, "domain": req.domain,
        "tokensUsed": format_tokens(job.tracker.total_tokens),
        "elapsedTime": format_elapsed(job.elapsed_seconds),
        "budgetUsd": job.budget_usd, "spentUsd": round(job.tracker.total_cost, 4),
        "agents": [{"agentId": a[0], "active": True, "priority": i} for i, a in enumerate(UI_AGENTS)],
        "createdAt": job.created_at, "updatedAt": job.updated_at,
        "error": job.error,
        "revising": job.revising,
        "reviewRound": job.review_round,
        "reviewMax": job.review_max,
        "source": job.source,  # "cli": started with `kiwis run`, read-only in the dashboard
    }


def agents_view(manager: JobManager) -> list[dict]:
    """Current state of each dashboard agent, aggregated across all pipelines."""
    status: dict[str, str] = defaultdict(lambda: "idle")
    errors: dict[str, int] = defaultdict(int)
    tokens: dict[str, int] = defaultdict(int)
    cost: dict[str, float] = defaultdict(float)
    for job in manager.jobs.values():
        for i, step in enumerate(job.steps):
            _, role, _, ui_id, running = PHASE_TABLE[i]
            if step["status"] == "progress":
                status[ui_id] = running
            elif step["status"] == "waiting" and job.status == "active" and status[ui_id] == "idle":
                status[ui_id] = "waiting"
            elif step["status"] == "failed":
                errors[ui_id] += 1
        if job.revising:  # writer is rewriting the paper after a review round
            status["latex"] = "executing"
            if status["revisor"] == "reviewing":
                status["revisor"] = "waiting"
        for role, usage in job.tracker.by_agent().items():
            ui_id = ROLE_TO_UI_AGENT.get(role)
            if ui_id:
                tokens[ui_id] += usage["tokens"]
                cost[ui_id] += usage["costUsd"]
    now = now_iso()
    return [{
        "id": id_, "name": name, "icon": icon, "color": color, "status": status[id_],
        "metadata": {"tokensUsed": tokens[id_], "costUsd": round(cost[id_], 4), "startTime": now,
                     "lastActivity": now, "outputItems": 0, "errorCount": errors[id_],
                     "isHealthy": errors[id_] == 0},
    } for id_, name, icon, color in UI_AGENTS]


def health_view(manager: JobManager) -> dict:
    agents = agents_view(manager)
    return {
        "totalAgents": len(agents),
        "activeAgents": sum(1 for a in agents if a["status"] not in ("idle", "waiting")),
        "healthyAgents": sum(1 for a in agents if a["metadata"]["isHealthy"]),
        "unhealthyAgents": sum(1 for a in agents if not a["metadata"]["isHealthy"]),
        "lastHeartbeat": now_iso(),
    }


def cost_view(manager: JobManager, pipeline_id: str | None) -> dict:
    jobs = [manager.get(pipeline_id)] if pipeline_id else list(manager.jobs.values())
    uptime = jobs[0].elapsed_seconds if pipeline_id and jobs else time.monotonic() - manager.started_at
    return {
        "tokensUsed": sum(j.tracker.total_tokens for j in jobs),
        "costUsd": f"{sum(j.tracker.total_cost for j in jobs):.4f}",
        "uptime": format_elapsed(uptime), "snapshotAt": now_iso(),
        "estimated": True,
    }


def cost_history(jobs: list[Job], days: int | None = None) -> list[dict]:
    """Tokens and estimated cost per UTC day over the given jobs (oldest first); ``days`` keeps only the last N days.
    ``pipelines`` counts the jobs that spent something that day."""
    by_day: dict[str, dict] = {}
    for job in jobs:
        for r in job.tracker.records:
            day = datetime.fromtimestamp(r.timestamp, timezone.utc).date().isoformat()
            d = by_day.setdefault(day, {"tokens": 0, "cost": 0.0, "jobs": set()})
            d["tokens"] += r.total_tokens
            d["cost"] += r.cost_usd
            d["jobs"].add(job.id)
    if days:
        cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days - 1)).isoformat()
        by_day = {k: v for k, v in by_day.items() if k >= cutoff}
    return [{"date": day, "tokens": d["tokens"], "costUsd": f"{d['cost']:.4f}", "pipelines": len(d["jobs"])}
            for day, d in sorted(by_day.items())]


def cost_breakdown(job: Job) -> dict:
    return {ROLE_TO_UI_AGENT.get(role, role): {"tokens": u["tokens"], "costUsd": f"{u['costUsd']:.4f}"}
            for role, u in job.tracker.by_agent().items()}


def paper_view(manager: JobManager, job: Job) -> dict | None:
    state = job.state
    if not state.paper_draft:
        return None
    content = state.paper_draft.get("content", {}) or {}
    review = review_view(job)
    pdf = (job.output_dir / "paper.pdf")
    return {
        "title": content.get("title", "Untitled"),
        "authors": ["Kiwis Research System"],
        "abstract": (content.get("sections", {}) or {}).get("abstract") or content.get("abstract", ""),
        "pdfUrl": f"/api/v1/results/{job.id}/artifacts/paper.pdf/download?inline=true" if pdf.exists() else None,
        "metrics": review["metrics"],
        "overallScore": round(sum(m["score"] for m in review["metrics"]) / len(review["metrics"]), 1)
        if review["metrics"] else 0,
        "reviewConsensus": review["consensus"],
        "artifacts": manager.list_artifacts(job),
        "versions": job.state.paper_history,
        "references": job.state.references,
        "citationReport": job.state.paper_draft.get("citation_report"),
        "revisionNotes": content.get("revision_notes", []),
    }


def review_view(job: Job) -> dict:
    """Peer-review scores of the latest round plus the history of all rounds."""
    reviews = [r for r in job.state.review_feedback if isinstance(r, dict)]
    feedback = reviews[-1] if reviews else {}
    metrics = []
    if feedback:
        weaknesses = [w for w in feedback.get("weaknesses", []) if isinstance(w, dict)]
        scores = category_scores(feedback)
        for key, label, color in REVIEW_CATEGORIES:
            related = [w for w in weaknesses if w.get("category") == key]
            metrics.append({"name": label, "score": scores[key], "maxScore": 10, "color": color,
                            "description": "; ".join(w.get("description", "") for w in related)[:300]
                            or "Sin objeciones"})
    verdict = verdict_of(feedback)
    return {
        "metrics": metrics,
        "consensus": VERDICT_TO_CONSENSUS.get(verdict, "borderline"),
        "rounds": [round_summary(r, i + 1) for i, r in enumerate(reviews)],
        "revisionRound": job.state.revision_round,
    }


def config_view(settings) -> dict:
    """Effective (non-secret) configuration: agents, provider availability, sandbox and memory."""
    from ..models.factory import infer_provider_name

    providers = {}
    for name, cfg in settings.providers.providers.items():
        env = cfg.api_key_env_var
        providers[name] = {
            "name": cfg.name, "type": cfg.provider_type.value, "defaultModel": cfg.default_model,
            "baseUrl": cfg.base_url, "models": cfg.supported_models,
            # Only report whether a key is present, never its value
            "available": True if env is None else bool(os.environ.get(env)),
            "apiKeyEnvVar": env,
        }
    agents = {}
    for role in type(settings.agents).model_fields:
        a = getattr(settings.agents, role)
        agents[role] = {"model": a.model, "provider": a.provider or infer_provider_name(a.model),
                        "temperature": a.temperature, "maxTokens": a.max_tokens, "enabled": a.enabled}
    return {
        "project": settings.project_name,
        "agents": agents,
        "providers": providers,
        "sandbox": settings.sandbox.model_dump(),
        # `url` may embed credentials (a PostgreSQL DSN): report only whether one is set
        "memory": {**settings.memory.model_dump(exclude={"url"}), "urlConfigured": bool(settings.memory.url)},
        "pipeline": settings.pipeline.model_dump(),
        # optional keys for literature search (only whether they are set, never the value)
        "services": {
            "semanticScholar": {
                "configured": bool(os.environ.get("SEMANTIC_SCHOLAR_API_KEY")),
                "envVar": "SEMANTIC_SCHOLAR_API_KEY",
                "note": "Without a key Semantic Scholar rate-limits shared IPs (HTTP 429); arXiv results are still used.",
            },
        },
    }


def _num(v):
    """A JSON-safe float (inf/nan -> None)."""
    import math
    return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def experiment_view(job: Job) -> dict:
    """The experiment in readable form, computed from the saved state with the same code the pipeline uses:
    hypothesis verdict, metric table (mean ± std per seed, roles, best), data used, quality warnings, every script run
    and the automatic corrections applied to the analysis and the paper."""
    from ..agents.data_analyst_agent import (has_results, hypothesis_outcome, identical_variants, metric_roles,
                                             proposed_copies)
    from ..agents.engineer_agent import constant_methods, implausible_metrics, majority_averages
    from ..agents.statistics import is_run_setting, seeds_vary
    from ..papers.dataset_check import dataset_mismatch, used_candidate, used_dataset

    state = job.state
    results = state.execution_results or {}
    hypothesis = state.hypothesis or ""
    metrics = {k: v for k, v in (results.get("metrics") or {}).items()
               if _num(v) is not None and not is_run_setting(k)}
    stats = results.get("metric_stats") or {}
    runs = results.get("per_seed") or []
    ran = has_results(results)
    sources = results.get("data_sources") or []

    # ---- verdict
    verdict = None
    if results.get("status"):
        if not ran:
            errors = [l.strip() for l in (results.get("stderr") or "").splitlines() if l.strip()]
            verdict = {"verdict": "untested", "detail": results.get("error") or (errors[-1][:300] if errors else ""),
                       "significanceTested": False, "comparisons": []}
        else:
            outcome = hypothesis_outcome(metrics, hypothesis, runs)
            verdict = ({"verdict": outcome["verdict"], "detail": outcome["detail"],
                        "significanceTested": outcome["significance_tested"],
                        "comparisons": [{**c, "proposedValue": _num(c["proposedValue"]),
                                         "baselineValue": _num(c["baselineValue"]), "p": _num(c["p"])}
                                        for c in outcome["comparisons"]]}
                       if outcome else {"verdict": "undetermined", "detail": "", "significanceTested": False,
                                        "comparisons": []})

    # ---- metric table
    roles = metric_roles(metrics, hypothesis)
    rows = []
    for name, value in metrics.items():
        s = stats.get(name) or {}
        info = roles.get(name) or {"kind": None, "lowerIsBetter": None, "role": "other", "best": False}
        rows.append({"name": name, "mean": _num(s.get("mean", value)), "std": _num(s.get("std")) if s else None,
                     "n": s.get("n", 1), **info})
    rows.sort(key=lambda r: (r["kind"] or "~", {"proposed": 0, "baseline": 1, "ablation": 2}.get(r["role"], 3),
                             r["name"]))

    # ---- data
    mismatch = dataset_mismatch(hypothesis, results)
    data = {
        "sources": sources,
        "used": used_dataset(results),
        "chosen": used_candidate(results),
        "inferred": any("identified from the printed column names" in s for s in sources),
        "synthetic": any("synthetic" in s.lower() for s in sources),
        "candidates": results.get("dataset_candidates") or [],
        "searchNames": results.get("dataset_search_names") or [],
        "network": results.get("network"),
        "mismatch": {"named": mismatch[0], "used": mismatch[1]} if mismatch else None,
    }

    # ---- quality warnings (codes; the dashboard words them)
    warnings: list[dict] = []
    if results.get("status") == "failed":
        warnings.append({"code": "failed"})  # the error itself is shown with the verdict
    if ran:
        if data["synthetic"]:
            warnings.append({"code": "synthetic"})
        elif not sources:
            warnings.append({"code": "no_source"})
        n_seeds = max((s.get("n", 1) for s in stats.values()), default=1)
        if n_seeds < 2:
            warnings.append({"code": "single_run"})
        elif not seeds_vary(runs):
            warnings.append({"code": "identical_seeds", "detail": str(n_seeds)})
        if kinds := identical_variants(metrics):
            warnings.append({"code": "identical_methods", "detail": ", ".join(kinds)})
        elif copies := proposed_copies(metrics):
            warnings.append({"code": "proposed_copies", "detail": ", ".join(copies)})
        for issue in implausible_metrics(metrics):
            warnings.append({"code": "implausible", "detail": issue})
        if constant := constant_methods(runs):
            warnings.append({"code": "constant_method", "detail": ", ".join(constant)})
        if averages := majority_averages(state.artifacts.get("experiment_code") or ""):
            warnings.append({"code": "majority_average", "detail": ", ".join(averages)})
    if families := sorted({m.get("family", "") for m in
                           ((state.paper_draft or {}).get("content") or {}).get("method_mismatches") or []
                           if isinstance(m, dict)}):
        warnings.append({"code": "method_mismatch", "detail": ", ".join(families)})
    if results.get("kept_earlier_run"):
        warnings.append({"code": "kept_earlier_run"})

    # ---- automatic corrections
    content = (state.paper_draft or {}).get("content") or {}
    report = (state.paper_draft or {}).get("citation_report") or content.get("citation_report") or {}
    corrections = {
        "conclusions": [{"before": c.get("original", ""), "after": c.get("corrected", "")}
                        for c in (state.analysis or {}).get("corrected_conclusions") or [] if isinstance(c, dict)],
        "hypothesisClaims": [{"section": c.get("section", ""), "before": c.get("original", ""),
                              "after": c.get("replacement", "")}
                             for c in content.get("hypothesis_fixes") or [] if isinstance(c, dict)],
        "datasetNames": [{"section": c.get("section", ""), "before": c.get("replaced", ""), "after": c.get("with", ""),
                          "count": c.get("count", 1)}
                         for c in content.get("dataset_fixes") or [] if isinstance(c, dict)],
        "citations": [{"section": c.get("section", ""), "before": c.get("original") or "",
                       "after": c.get("rewritten") or c.get("cleaned", ""), "removed": c.get("removed", [])}
                      for c in report.get("repairs") or [] if isinstance(c, dict)],
    }

    analysis = state.analysis or {}
    attempts = results.get("attempts") or []
    if not attempts and state.artifacts.get("experiment_code"):  # runs saved before attempts were recorded
        attempts = [{"attempt": 1, "code": state.artifacts["experiment_code"], "status": results.get("status", ""),
                     "stdout": (results.get("stdout") or "")[-2000:], "stderr": (results.get("stderr") or "")[-2000:],
                     "used": True}]
    return {
        "hypothesis": hypothesis,
        "status": results.get("status"),
        "debugIterations": results.get("debug_iterations", 0),
        "verdict": verdict,
        "metrics": rows,
        "perSeed": [{k: _num(v) for k, v in r.items()} for r in runs],
        "data": data,
        "warnings": warnings,
        "analysis": {k: analysis.get(k) or [] for k in ("conclusions", "limitations", "recommendations")},
        "attempts": attempts,
        "corrections": corrections,
    }


def _json_safe(value):
    """``value`` with every non-finite float replaced by None (JSON has no NaN / Infinity)."""
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return _num(value) if isinstance(value, float) else value


def reproducibility_view(job: Job, settings, running: bool) -> dict:
    """The run's manifest (the saved ``manifest.json``, else built now) and its re-runs, newest first."""
    import json
    from ..execution.reproducibility import build_manifest, experiment_code, list_reproductions

    path = job.output_dir / "manifest.json"
    manifest = None
    if path.exists():
        try:
            manifest = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            manifest = None
    if manifest is None and (job.state.execution_results or {}).get("status"):
        manifest = build_manifest(job.state, settings)
    return _json_safe({
        "manifest": manifest,
        "canReproduce": bool(experiment_code(job.state)) and job.status in ("completed", "failed") and not running,
        "running": running,
        "reproductions": list_reproductions(job.output_dir),
    })
