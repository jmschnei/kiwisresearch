"""Statistics over repeated runs (seeds), computed in code so no model has to invent or compute them.

The experiment script repeats the experiment with several seeds and prints one ``SEED_RESULTS: {...}`` line per
seed. From those lines this module computes mean, standard deviation and a two-sided paired t-test between the
proposed method and a baseline (the seeds pair the runs: same split and seed for both methods).
Only the standard library is used (the t distribution via the regularized incomplete beta function).
"""

from __future__ import annotations

import ast
import json
import math
import re
from typing import Optional

ALPHA = 0.05
MIN_SEEDS = 3

# Run settings the scripts print next to their metrics ("seed: 2", "n_seeds = 5"); they are not results.
_RUN_SETTING = re.compile(r"(?:random[_ ]?)?seeds?|n[_ ]?seeds|num[_ ]?seeds|random[_ ]?state|n[_ ]?runs", re.IGNORECASE)


def is_run_setting(name: str) -> bool:
    """Whether a printed "metric" is really a run setting such as the seed."""
    return bool(_RUN_SETTING.fullmatch(name.strip()))


def parse_seed_results(stdout: str) -> list[dict]:
    """The flat numeric objects of all ``SEED_RESULTS:`` lines (JSON or a printed Python dict), in order; a repeated
    seed replaces the earlier line."""
    runs: dict = {}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("SEED_RESULTS:"):
            continue
        payload = line.split(":", 1)[1].strip()
        try:
            data = json.loads(payload)
        except ValueError:
            try:
                data = ast.literal_eval(re.sub(r"\b(?:np|numpy)\.\w+\(([^()]*)\)", r"\1", payload))
            except (ValueError, SyntaxError):
                continue
        if not isinstance(data, dict):
            continue
        flat = {str(k): float(v) for k, v in data.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))}
        seed = flat.pop("seed", len(runs))
        if flat:
            runs[seed] = flat
    return list(runs.values())


def summarize(runs: list[dict]) -> dict:
    """{metric: {"mean", "std", "n"}} over the runs that report the metric (std is the sample std, 0 for n = 1)."""
    names = list(dict.fromkeys(k for r in runs for k in r))
    stats = {}
    for name in names:
        values = [r[name] for r in runs if name in r]
        mean = sum(values) / len(values)
        std = math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1)) if len(values) > 1 else 0.0
        stats[name] = {"mean": mean, "std": std, "n": len(values)}
    return stats


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the incomplete beta function (Lentz's method)."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t: float, df: int) -> float:
    """Two-sided p-value of Student's t with ``df`` degrees of freedom."""
    if math.isinf(t):
        return 0.0
    return _betainc(df / 2.0, 0.5, df / (df + t * t))


def paired_test(a: list[float], b: list[float]) -> Optional[dict]:
    """Two-sided paired t-test of a vs. b: {"t", "p", "n", "mean_diff"}; None with fewer than 2 pairs. Identical
    pairs give p = 1; a constant non-zero difference gives p = 0."""
    n = min(len(a), len(b))
    if n < 2:
        return None
    diffs = [x - y for x, y in zip(a[:n], b[:n])]
    mean = sum(diffs) / n
    sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1))
    if sd == 0.0:
        return {"t": 0.0 if mean == 0 else math.copysign(math.inf, mean), "p": 1.0 if mean == 0 else 0.0,
                "n": n, "mean_diff": mean}
    t = mean / (sd / math.sqrt(n))
    return {"t": t, "p": t_two_sided_p(t, n - 1), "n": n, "mean_diff": mean}


def constant(values: list[float]) -> bool:
    """All values equal up to float noise (a seed loop whose seed changes nothing gives 0.9529, 0.9529, ...)."""
    return len(values) > 1 and all(math.isclose(v, values[0], rel_tol=1e-9, abs_tol=1e-12) for v in values)


def seeds_vary(runs: list[dict]) -> bool:
    """Whether the repetitions differ on at least one metric. Identical results on every metric mean the seed did
    not reach the data split or the models: the repetitions are one run copied, with no real variance, and a t-test
    on them is meaningless (a constant difference gives p = 0)."""
    names = {k for r in runs for k in r}
    return any(not constant([r[n] for r in runs if n in r]) for n in names if sum(n in r for r in runs) > 1)


def paired_values(runs: list[dict], first: str, second: str) -> tuple[list[float], list[float]]:
    """Values of two metrics from the runs that report both (pairing by run)."""
    both = [r for r in runs if first in r and second in r]
    return [r[first] for r in both], [r[second] for r in both]
