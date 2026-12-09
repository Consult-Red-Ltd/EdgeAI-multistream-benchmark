"""Small stats helpers (no numpy: keeps the harness dependency-free on both boards)."""
from __future__ import annotations

import math
from typing import Iterable, Sequence


def percentile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile, q in [0, 100]. NaN on empty input."""
    if not sorted_vals:
        return math.nan
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo))


def summarize(values: Iterable[float]) -> dict[str, float]:
    """mean / p50 / p95 / p99 / max / count for a list of samples."""
    v = sorted(values)
    if not v:
        return {"n": 0, "mean": math.nan, "p50": math.nan, "p95": math.nan,
                "p99": math.nan, "max": math.nan}
    return {
        "n": len(v),
        "mean": sum(v) / len(v),
        "p50": percentile(v, 50),
        "p95": percentile(v, 95),
        "p99": percentile(v, 99),
        "max": float(v[-1]),
    }
