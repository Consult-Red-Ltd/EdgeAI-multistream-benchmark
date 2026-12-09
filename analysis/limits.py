#!/usr/bin/env python3
"""Recompute "cameras held" from gbench result files and compare them with the original study.

    python analysis/limits.py                      # reads results/**/summary.json, prints the table + differences
    python analysis/limits.py --results DIR ...    # one or more result roots
    python analysis/limits.py --figures            # also draws analysis/figures/out/cameras_{h264,h265}.svg (matplotlib)
    python analysis/limits.py --runs               # also lists every level of every cell (FPS, p95, CPU, pass/fail)

Every gbench run directory holds summary.json (one record per level) and env_info.json (the config used). A run
passes when all of these hold (the criterion in docs/METHOD.md):
  * slowest stream >= 0.95 * 15 FPS, p95 end-to-end latency <= 250 ms, no pipeline error;
  * zone-alarm mode: zonealarm read >= 97 % of the exported frames, raised an alarm in some frame, and (Qualcomm)
    no NPU execution was rejected (npu_exec_failures == 0);
  * Raspberry Pi: no under-voltage (now or since boot) and no active throttling in the measurement window.
A level is held when every repetition passed and there are at least 3 repetitions. The limit of a cell is the
highest held level. A cell is (board, model, stream, codec); the config of every run tells the board (`platform`).
"""
import argparse
import glob
import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET, P95, MIN_REPS = 15.0, 250.0, 3
P8L, P10H, PRUB, PRB5 = "RPi 5 + Hailo-8L", "RPi 5 + Hailo-10H", "Rubik Pi 3", "RB5 Gen2"
BOARDS = (P8L, P10H, PRUB, PRB5)
# platform (config `platform:`) -> (board, codecs it counts for). On the Raspberry Pi H.264 cells come from the
# software-decode configs and H.265 cells from the hardware-HEVC "hwfast" configs (one method per board and codec).
PLATFORM = {
    "rpi5_hailo_trixie": (P8L, ("h264",)),
    "rpi5_hailo_trixie_batch": (P8L, ("h264",)),
    "rpi5_hailo_trixie_hwfast": (P8L, ("h265",)),
    "rpi5_hailo_trixie_batch_hwfast": (P8L, ("h265",)),
    "rpi5_hailo10h_trixie": (P10H, ("h264",)),
    "rpi5_hailo10h_trixie_nhcw_rr": (P10H, ("h264",)),
    "rpi5_hailo10h_trixie_hwfast": (P10H, ("h265",)),
    "rpi5_hailo10h_trixie_nhcw_rr_hwfast": (P10H, ("h265",)),
    "rubik_qcs6490_hybrid9_raw": (PRUB, ("h264", "h265")),
    "rubik_qcs6490_hybrid16_raw": (PRUB, ("h264", "h265")),
    "qcs8550_rb5gen2_qnn_quiet": (PRB5, ("h264", "h265")),
    "qcs8550_rb5gen2_qnn_quiet2p": (PRB5, ("h264", "h265")),
}


def power_problem(r):
    """Raspberry Pi `vcgencmd get_throttled` OR-ed over the window: under-voltage now (bit 0) or since boot (bit 16),
    or capping / throttling / soft temperature limit now (bits 1-3)."""
    t = r.get("throttled_or")
    if not t:
        return None
    v = int(t, 16)
    return f"throttled {t}" if (v & 0xF or v & 0x10000) else None


def output_problem(r):
    if r.get("mode") != "zone-alarm":
        return None
    if r.get("zone_error"):
        return f"zone_error {r['zone_error']}"
    exported = (r.get("out_fps_total") or 0) * (r.get("elapsed_s") or 0)
    zf = r.get("zone_frames") or 0
    if exported and zf < 0.97 * exported:
        return f"zonealarm read {zf} of {exported:.0f} exported frames"
    if not r.get("alarm_ratio"):
        return "no alarm in any frame (empty detections?)"
    if r.get("npu_exec_failures"):
        return f"{r['npu_exec_failures']} failed NPU executions"
    return None


def problem(r):
    """Why one summary.json record fails the criterion, or None when it passes."""
    p95 = (r.get("latency_e2e_ms") or {}).get("p95")
    why = power_problem(r)
    if why is None:
        if (r.get("out_fps_min_stream") or 0) < 0.95 * TARGET:
            why = f"slowest stream {r.get('out_fps_min_stream') or 0:.2f} FPS"
        elif p95 is None or p95 > P95:
            why = f"p95 {p95} ms"
        elif r.get("errors"):
            why = f"errors {r['errors']}"
        else:
            why = output_problem(r)
    return why


def load(roots):
    """(board, model, stream, codec, platform, mode, N) -> [run]; run = dict(ok, why, fmin, p95, cpu, src)."""
    runs, skipped = defaultdict(list), defaultdict(int)
    files = sorted({f for root in roots for f in glob.glob(os.path.join(root, "**", "summary.json"), recursive=True)})
    for f in files:
        d = os.path.dirname(f)
        if "_parts" in d.replace("\\", "/").split("/"):
            skipped["one process of a two-process run (the combined run is counted)"] += 1
            continue
        env_path = os.path.join(d, "env_info.json")
        if not os.path.exists(env_path):
            skipped["no env_info.json"] += 1
            continue
        try:
            cfg = json.load(open(env_path)).get("config", {})
            records = json.load(open(f))
        except (OSError, ValueError):
            skipped["unreadable summary.json or env_info.json"] += 1
            continue
        board, codecs = PLATFORM.get(cfg.get("platform"), (None, ()))
        if board is None:
            skipped[f"platform {cfg.get('platform')} (not a final config)"] += 1
            continue
        vars_ = cfg.get("vars", {})
        if cfg["platform"].startswith("rpi5_hailo10h_trixie_nhcw") and str(vars_.get("nhcw_nt", "true")) != "true":
            skipped["10H shared hailonet without NHCW repack (control)"] += 1
            continue
        if "_batch" in cfg["platform"] and str(vars_.get("rr_mode", 0)) != "0":
            skipped["8L batch with a non-funnel hailoroundrobin mode"] += 1
            continue
        model = "YOLO26n" if "26n" in os.path.basename(cfg.get("model", {}).get("path", "")) else "YOLOv6n"
        for r in records:
            if "n_streams" not in r or r.get("mode") not in ("zone-alarm", "full-pipeline"):
                continue
            codec = r["codec"].replace("sub", "")
            if codec not in codecs:
                continue
            stream = "640x360" if r["codec"].endswith("sub") else "1080p"
            # the model actually used can be overridden with --model; env_info records the effective one
            p95 = (r.get("latency_e2e_ms") or {}).get("p95")
            why = problem(r)
            runs[(board, model, stream, codec, cfg["platform"], r["mode"], r["n_streams"])].append(dict(
                ok=why is None, why=why, fmin=r.get("out_fps_min_stream"), p95=p95,
                cpu=r.get("cpu_total_avg_pct"), src=os.path.relpath(d, ROOT)))
    return runs, skipped


def limit_one(runs, cell, platform):
    """Highest level of one config where every repetition passed (zone-alarm runs preferred, full-pipeline as fallback)."""
    for mode in ("zone-alarm", "full-pipeline"):
        lv = {k[6]: v for k, v in runs.items() if k[:6] == cell + (platform, mode)}
        held = [n for n, v in lv.items() if all(x["ok"] for x in v)]
        if not held:
            continue
        n = max(held)
        nxt = sorted((k, v) for k, v in lv.items() if k > n)
        if not nxt:          # the alarm step cannot raise a limit: a failing level without it also bounds the cell
            other = {k[6]: v for k, v in runs.items() if k[:5] == cell + (platform,) and k[5] != mode}
            nxt = sorted((k, v) for k, v in other.items() if k > n and not all(x["ok"] for x in v))
        return dict(n=n, mode=mode, reps=len(lv[n]), next=nxt[0] if nxt else None, platform=platform)
    return None


def limit(runs, board, model, stream, codec):
    """A cell can be measured with several configs (e.g. Hailo-8L YOLO26n: one hailonet per camera or one shared batched
    hailonet; RB5 YOLOv6n 640x360: one or two processes). Each config is evaluated on its own; the cell takes the best."""
    cell = (board, model, stream, codec)
    best = None
    for platform in sorted({k[4] for k in runs if k[:4] == cell}):
        lim = limit_one(runs, cell, platform)
        if lim and (best is None or lim["n"] > best["n"]):
            best = lim
    return best


def draw(got, codec, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    col = {P8L: "#f47230", P10H: "#00b894", PRUB: "#257de0", PRB5: "#8e44ad"}
    fig, axes = plt.subplots(2, 2, figsize=(10.5, 6.4), sharex=True, sharey=True)
    for r, stream in enumerate(("1080p", "640x360")):
        for c, model in enumerate(("YOLO26n", "YOLOv6n")):
            ax = axes[r][c]
            for bi, board in enumerate(BOARDS):
                lim = got.get((board, model, stream, codec))
                if lim:
                    ax.barh(bi, lim["n"], height=0.62, color=col[board])
                    ax.text(lim["n"] + 1, bi, str(lim["n"]), va="center", fontweight="bold")
                else:
                    ax.text(0.5, bi, "not measured", va="center", fontsize=8, color="#666")
            ax.set_yticks(range(len(BOARDS)))
            ax.set_yticklabels(BOARDS, fontsize=9)
            ax.set_ylim(len(BOARDS) - 0.4, -0.6)
            ax.set_xlim(0, 70)
            ax.grid(axis="x", color="#e6e6e6")
            ax.set_axisbelow(True)
            ax.set_title(f"{model} · {stream.replace('x', '×')}", loc="left", fontsize=10, fontweight="bold")
    fig.suptitle(f"Concurrent streams within the criteria: {codec.upper().replace('H', 'H.')}, 15 FPS",
                 x=0.01, ha="left", fontweight="bold")
    fig.subplots_adjust(left=0.14, right=0.98, top=0.88, bottom=0.08, wspace=0.08, hspace=0.3)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fig.savefig(path)
    plt.close(fig)
    print("wrote", os.path.relpath(path, ROOT))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", nargs="+", default=[os.path.join(ROOT, "results")])
    ap.add_argument("--figures", action="store_true")
    ap.add_argument("--runs", action="store_true")
    a = ap.parse_args()
    runs, skipped = load(a.results)
    for k, v in sorted(skipped.items()):
        print(f"skipped {v} run dir(s): {k}")
    expected = json.load(open(os.path.join(ROOT, "analysis", "expected_results.json")))["cells"]
    got, diff = {}, 0
    print(f"\n{'board':<20}{'model':<9}{'stream':<9}{'codec':<6}{'held':>5}{'expected':>9}  note")
    for cell in expected:
        for codec in ("h264", "h265"):
            key = (cell["board"], cell["model"], cell["stream"], codec)
            lim = limit(runs, *key)
            got[key] = lim
            exp = cell[codec]
            if lim is None:
                note, held = "no passing level measured", "-"
            else:
                held = lim["n"]
                notes = []
                if lim["reps"] < MIN_REPS:
                    notes.append(f"only {lim['reps']} repetition(s) at the limit")
                if lim["mode"] != "zone-alarm":
                    notes.append("from full-pipeline runs (no alarm step)")
                if lim["next"] is None:
                    notes.append("no failing higher level measured: lower bound")
                else:
                    n2, v2 = lim["next"]
                    reasons = sorted({x["why"] for x in v2 if x["why"]})
                    notes.append(f"{n2}: {sum(x['ok'] for x in v2)}/{len(v2)} passed ({'; '.join(reasons)[:80]})")
                note = lim["platform"] + ": " + ", ".join(notes)
            mark = "" if held == exp else "  <-- differs"
            diff += held != exp
            print(f"{cell['board']:<20}{cell['model']:<9}{cell['stream']:<9}{codec:<6}{held:>5}{exp:>9}  {note}{mark}")
    print(f"\n{diff} of {2 * len(expected)} cells differ from the original study")
    if a.runs:
        for k in sorted(runs):
            for x in runs[k]:
                print(*k, "PASS" if x["ok"] else f"FAIL ({x['why']})", f"fmin={x['fmin']}", f"p95={x['p95']}",
                      f"cpu={x['cpu']}", x["src"], sep="  ")
    if a.figures:
        for codec in ("h264", "h265"):
            draw(got, codec, os.path.join(ROOT, "analysis", "figures", "out", f"cameras_{codec}.svg"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
