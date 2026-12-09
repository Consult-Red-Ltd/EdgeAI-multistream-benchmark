#!/usr/bin/env python3
"""Pass/fail verdict for one gbench run, with the same rules as analysis/limits.py (docs/METHOD.md).

    verdict.py check <run dir> [--npu-log LOG]
        Prints "PASS ..." or "FAIL <reason> ...". With --npu-log, first counts the lines "Graph execution failed" in the
        gbench log of that run (qtimlqnn reports rejected NPU executions only there, and still pushes the frame on) and
        stores the count in summary.json as npu_exec_failures, so the analysis sees it later.

    verdict.py combine <run dir of process 1> <run dir of process 2> <result root>
        Two gbench processes measured at the same time on one board (RB5 Gen2, YOLOv6n 640x360) -> one run directory
        <result root>/<name of process 1>-2p with: cameras = sum, slowest stream = min, latency percentiles = max,
        errors, zone frames and NPU failures = sums, CPU = board-wide value. Prints the new directory.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "analysis"))
from limits import problem  # noqa: E402


def record(run_dir):
    rows = json.load(open(os.path.join(run_dir, "summary.json")))
    recs = [x for x in rows if "n_streams" in x]
    return rows, (recs[-1] if recs else None)


def check(run_dir, npu_log=None):
    try:
        rows, r = record(run_dir)
    except (OSError, ValueError) as e:
        return f"FAIL no result ({e.__class__.__name__}) {run_dir}"
    if r is None:
        return f"FAIL no result {run_dir}"
    if npu_log:
        try:
            n = sum(line.count("Graph execution failed") for line in open(npu_log, errors="replace"))
        except OSError:
            n = None
        if n is not None:
            r["npu_exec_failures"] = n
            json.dump(rows, open(os.path.join(run_dir, "summary.json"), "w"), indent=2, ensure_ascii=False)
    why = problem(r)
    p95 = (r.get("latency_e2e_ms") or {}).get("p95")
    exported = (r.get("out_fps_total") or 0) * (r.get("elapsed_s") or 0)
    facts = (f"N={r['n_streams']} min {r.get('out_fps_min_stream') or 0:.2f} p95 {p95 if p95 is None else round(p95)} "
             f"cpu {r.get('cpu_total_avg_pct')} zone {r.get('zone_frames')}/{exported:.0f} alarm {r.get('alarm_ratio')} "
             f"npu_fail {r.get('npu_exec_failures', '-')}")
    return ("PASS " if why is None else f"FAIL {why} | ") + facts + " " + run_dir


def combine(d1, d2, root):
    def ts(name):
        m = re.search(r"_(\d{8})-(\d{6})-", name)
        return int(m.group(2)[:2]) * 3600 + int(m.group(2)[2:4]) * 60 + int(m.group(2)[4:]) if m else None

    a, b = (os.path.basename(os.path.normpath(d)) for d in (d1, d2))
    if ts(a) is not None and ts(b) is not None and abs(ts(a) - ts(b)) > 60:
        sys.exit(f"{a} and {b} did not start together")
    ra, rb = record(d1)[1], record(d2)[1]
    if ra is None or rb is None:
        sys.exit("a process has no result")
    r = dict(ra)
    r["n_streams"] = ra["n_streams"] + rb["n_streams"]
    r["out_fps_min_stream"] = min(ra.get("out_fps_min_stream") or 0, rb.get("out_fps_min_stream") or 0)
    r["out_fps_total"] = (ra.get("out_fps_total") or 0) + (rb.get("out_fps_total") or 0)
    r["out_fps_per_stream"] = r["out_fps_total"] / r["n_streams"]
    r["latency_e2e_ms"] = dict(ra.get("latency_e2e_ms") or {})
    for k, v in (rb.get("latency_e2e_ms") or {}).items():
        if isinstance(v, (int, float)) and isinstance(r["latency_e2e_ms"].get(k), (int, float)):
            r["latency_e2e_ms"][k] = max(r["latency_e2e_ms"][k], v)
    r["errors"] = (ra.get("errors") or []) + (rb.get("errors") or [])
    za, zb = ra.get("zone_frames") or 0, rb.get("zone_frames") or 0
    r["zone_frames"] = za + zb
    if za + zb:
        r["alarm_ratio"] = ((ra.get("alarm_ratio") or 0) * za + (rb.get("alarm_ratio") or 0) * zb) / (za + zb)
    r["zone_error"] = ra.get("zone_error") or rb.get("zone_error")
    r["npu_exec_failures"] = (ra.get("npu_exec_failures") or 0) + (rb.get("npu_exec_failures") or 0)
    r["teardown_hung"] = bool(ra.get("teardown_hung") or rb.get("teardown_hung"))
    r["combined_from"] = [a, b]
    out = os.path.join(root, a + "-2p")
    os.makedirs(out, exist_ok=True)
    json.dump([r], open(os.path.join(out, "summary.json"), "w"), indent=2, ensure_ascii=False)
    env = json.load(open(os.path.join(d1, "env_info.json")))
    env["combined"] = "two gbench processes at the same time, each with half of the cameras (tools/find_limit.sh, EB_PROCS=2)"
    json.dump(env, open(os.path.join(out, "env_info.json"), "w"), indent=2, ensure_ascii=False)
    return out


def main():
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] == "check":
        log = a[a.index("--npu-log") + 1] if "--npu-log" in a else None
        print(check(a[1], log))
    elif len(a) == 4 and a[0] == "combine":
        print(combine(a[1], a[2], a[3]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
