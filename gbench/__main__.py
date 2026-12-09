"""CLI:  python3 -m gbench {preflight|run|show} --config configs/<board>.yaml [...]"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import signal
import sys
import threading
import time
import uuid
from typing import Any

import yaml

from . import preflight as pf


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EB_DEFAULTS = {"EB_ROOT": REPO_ROOT, "EB_BUILD": os.path.join(REPO_ROOT, "build"),
               "EB_MODELS": os.path.join(REPO_ROOT, "models", "out")}


def expand_eb(text: str) -> str:
    """Replace ${EB_*} in a config with the environment value, or the default for EB_ROOT (this checkout),
    EB_BUILD (<root>/build: our compiled components) and EB_MODELS (<root>/models/out). Only ${EB_...} is touched,
    so shell snippets inside the config (preflight commands) keep their own $ syntax."""
    import re

    def sub(m: "re.Match[str]") -> str:
        name = m.group(1)
        val = os.environ.get(name) or EB_DEFAULTS.get(name)
        if val is None:
            raise SystemExit(f"config uses ${{{name}}} but it is not set in the environment")
        return val
    return re.sub(r"\$\{(EB_[A-Z0-9_]+)\}", sub, text)


def load_config(path: str, args: argparse.Namespace) -> dict[str, Any]:
    with open(path) as f:
        cfg = yaml.safe_load(expand_eb(f.read()))
    if getattr(args, "sender_host", None):
        cfg["sender"]["host"] = args.sender_host
    if getattr(args, "sender_port", None):
        cfg["sender"]["port"] = args.sender_port
    if getattr(args, "model", None):
        cfg["model"]["path"] = args.model
    # GB_VARS="k=v,k2=v2" overrides config `vars` for one run (e.g. rr_mode=1); the result lands in env_info["config"]
    for kv in filter(None, os.environ.get("GB_VARS", "").split(",")):
        k, _, v = kv.partition("=")
        cfg.setdefault("vars", {})[k.strip()] = v.strip()
    return cfg


# --mode -> pipeline template key in the YAML. decode-only / preprocess-only cut the same branch after the
# decoder / after preprocessing (an `identity name=inf{i}` marks the branch end) so the CPU cost of each stage
# can be separated: cpu(preprocess-only) - cpu(decode-only) = scaling + colour conversion, etc.
MODE_TEMPLATE = {"full-pipeline": "full", "npu-only": "npu_only",
                 "decode-only": "decode_only", "preprocess-only": "preprocess_only",
                 "full-alarm": "full_alarm",
                 "full-alarm-native": "full_alarm_native",
                 "zone-alarm": "zone_alarm"}   # vendor detection export -> JSON -> tools/zonealarm (C++), see gbench/zone.py  # same alarm, decode + zone test in a C element (not in this repository)   # full pipeline + zone-intrusion alarm (gbench/postprocess.py)
REALTIME_MODES = ("full-pipeline", "decode-only", "preprocess-only", "full-alarm", "full-alarm-native", "zone-alarm")


def build_pipeline(cfg: dict[str, Any], mode: str, codec: str, n: int) -> tuple[str, dict[str, bool]]:
    """Concatenate N independent branches into one pipeline description."""
    tpl = cfg["pipeline"][MODE_TEMPLATE[mode]]
    model_path = os.path.expanduser(cfg["model"]["path"])
    # per-model hailofilter .so for the alarm mode (RPi): postprocess.filters {model-substring: so path}
    filters = cfg.get("postprocess", {}).get("filters", {})
    post_so = next((os.path.expanduser(v) for k, v in filters.items() if k in model_path), "")
    # {model_token} inside a config var (QNN delegate context cache key) = model file name without extension
    token = os.path.splitext(os.path.basename(model_path))[0]
    tvars = {k: (v.replace("{model_token}", token) if isinstance(v, str) else v) for k, v in cfg.get("vars", {}).items()}
    pp = cfg.get("postprocess", {})
    from .zone import det_dir  # noqa: E402
    zone_det_dir = det_dir()
    labels = os.path.expanduser(cfg.get("zonealarm", {}).get("labels", ""))
    zone_str = ";".join(f"{x},{y}" for x, y in pp.get("zone", [[0.20, 0.50], [0.80, 0.50], [0.80, 0.78], [0.20, 0.78]]))
    zone_kind = next((v.replace("native_", "") for k, v in pp.get("decoders_native", {}).items()
                      if k in model_path and v.startswith("native_")), "yolo26")
    branches = []
    # optional per-group part (`<template>_group`, vars.group = cameras per group, e.g. Qualcomm batching: qtibatch ->
    # qtimlvconverter -> qtimlqnn (batch-G model) -> qtimldemux); camera i is slot k = i % G of group g = i // G
    G = int(tvars.get("group", 1) or 1)
    for i in range(n):
        s = cfg["sender"]
        url = f"rtsp://{s['host']}:{s.get('port', 8554)}/{codec}/s{i}"
        # h264sub / h265sub = the camera's 640x360 secondary stream: same decoder configuration as the main stream
        cc = cfg["codecs"].get(codec) or cfg["codecs"][codec[:-3]]
        # hybrid decode: streams beyond the HW decoder session limit fall back to a software decoder
        hw_max = cc.get("hw_max_streams")
        key = "decode_sw" if hw_max is not None and i >= hw_max else "decode"
        decode = cc[key].format(i=i)
        # software-decoded streams deliver system-memory frames; some converters (RB5: gles) need GBM memory there
        engine = cc.get("engine_sw", "gles") if key == "decode_sw" else "gles"
        branch = tpl.format(
            i=i, g=i // G, k=i % G, url=url, decode=decode, engine=engine,
            queue=cfg["pipeline"]["queue"], model=model_path, post_so=post_so,
            zone_kind=zone_kind, zone=zone_str, conf=pp.get("conf", 0.4), person=pp.get("person_class", 0),
            det_file=f"{zone_det_dir}/det{i}.json", labels=labels,
            latency=cfg["rtsp"]["latency_ms"], protocols=cfg["rtsp"]["protocols"],
            w=cfg["model"]["input"], h=cfg["model"]["input"],
            **tvars,
        )
        branches.append(" ".join(branch.split()))
    # optional part shared by all branches, emitted once in front of them (`<template>_shared`, e.g. Hailo cross-camera
    # batching: hailoroundrobin -> ONE hailonet (batch = N) -> hailostreamrouter; branches link to rr.sink_{i} / sr.src_{i})
    shared_tpl = cfg["pipeline"].get(MODE_TEMPLATE[mode] + "_shared")
    if shared_tpl:
        router_pads = " ".join(f'src_{i}::input-streams="<sink_{i}>"' for i in range(n))
        shared = shared_tpl.format(n=n, router_pads=router_pads, model=model_path, post_so=post_so, **tvars)
        branches.insert(0, " ".join(shared.split()))
    group_tpl = cfg["pipeline"].get(MODE_TEMPLATE[mode] + "_group")
    if group_tpl:
        for g in range((n + G - 1) // G):
            part = group_tpl.format(g=g, model=model_path, post_so=post_so, **tvars)
            branches.insert(g, " ".join(part.split()))
    pipe = "  ".join(branches)
    has = {p: f"name={p}0" in pipe for p in ("parse", "dec", "pre", "inf", "det")}
    return pipe, has


def cmd_preflight(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, args)
    pre = cfg.get("preflight", {})
    info = pf.collect(pre.get("elements", []), pre.get("commands", {}))
    pf.main_print(info)
    if args.out:
        with open(args.out, "w") as f:
            json.dump(info, f, indent=2, ensure_ascii=False)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config, args)
    codecs = list(cfg["codecs"]) if args.codec == "both" else [args.codec]
    levels = [int(x) for x in args.streams.split(",")]
    target = cfg["stream"]["fps"]
    mode = args.mode

    if args.dry_run:
        for c in codecs:
            pipe, has = build_pipeline(cfg, mode, c, min(levels[0], 2))
            print(f"### {c} (N={min(levels[0], 2)}) probes={has}\n{pipe}\n")
        return 0

    import gi  # noqa: E402
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst  # noqa: E402
    Gst.init(None)
    from .runner import Level  # noqa: E402
    from .sysmon import SysMon  # noqa: E402
    from .hooks import Hooks, PowerSampler, power_summary  # noqa: E402

    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    shm_dir = os.path.join(args.shm_dir, f"gbench_{run_id}")
    os.makedirs(shm_dir, exist_ok=True)
    out_dir = os.path.join(args.out_dir, f"{cfg['platform']}_{mode}_{run_id}")
    state: dict[str, Any] = {"level": None}

    def finish(*_a: Any) -> None:
        if state["level"] is not None:
            state["level"].stop()
        os.makedirs(out_dir, exist_ok=True)
        if os.path.isdir(shm_dir):
            for f in os.listdir(shm_dir):
                shutil.copy2(os.path.join(shm_dir, f), out_dir)
            shutil.rmtree(shm_dir, ignore_errors=True)

    def on_signal(signum: int, _f: Any) -> None:
        print(f"\nsignal {signum}: stopping, saving partial results to {out_dir}")
        finish()
        sys.exit(130)

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    # Watchdog: a wedged pipeline (blocked inside native GStreamer/HailoRT code) never returns to
    # Python, so signal handlers don't run either. Save what we have and hard-exit instead.
    wd = {"deadline": None, "label": ""}

    def watchdog() -> None:
        while True:
            time.sleep(2)
            dl = wd["deadline"]
            if dl is not None and time.monotonic() > dl:
                print(f"\nWATCHDOG: level '{wd['label']}' exceeded its time budget (hung pipeline?) "
                      f"- saving partial results and exiting", flush=True)
                import faulthandler  # noqa: E402  (where is it stuck? Python stacks of all threads to the log)
                faulthandler.dump_traceback(all_threads=True)
                try:
                    # measured, but the teardown (set_state(NULL)) hung: keep the finished measurement, flag it
                    last = ({**wd["pending"], "teardown_hung": True} if wd.get("pending")
                            else {"codec": wd["label"], "errors": ["watchdog: hung"]})
                    _write_csv(rows + ([last] if wd.get("pending") else []), os.path.join(shm_dir, "summary.csv"))
                    with open(os.path.join(shm_dir, "summary.json"), "w") as f:
                        json.dump(rows + [last], f, indent=2, ensure_ascii=False)
                    _write_samples(mon, shm_dir)
                    # NOTE: do NOT call finish()/Level.stop() here - set_state(NULL) on a wedged pipeline
                    # blocks forever (that bug kept a run alive for an hour). Just copy files and die.
                    os.makedirs(out_dir, exist_ok=True)
                    for fn in os.listdir(shm_dir):
                        shutil.copy2(os.path.join(shm_dir, fn), out_dir)
                finally:
                    os._exit(3)

    threading.Thread(target=watchdog, daemon=True, name="watchdog").start()

    if mode == "zone-alarm":
        from .zone import clean_stale  # noqa: E402
        clean_stale()               # detection files left behind by a run the watchdog had to kill
    post = None
    if mode in ("full-alarm", "full-alarm-native"):
        from .postprocess import ZoneAlarm  # noqa: E402
        ppc = dict(cfg.get("postprocess", {}))
        if mode == "full-alarm-native":
            ppc["decoders"] = ppc.get("decoders_native", {})
        post = ZoneAlarm(ppc, os.path.expanduser(cfg["model"]["path"]))
    pre = cfg.get("preflight", {})
    env = pf.collect(pre.get("elements", []), pre.get("commands", {}))
    env["config"] = cfg
    stagger_ms = int(os.environ.get("GB_STAGGER_MS", "0") or 0)     # read by runner.Level.run; recorded for reproducibility
    env["run"] = {"id": run_id, "mode": mode, "codecs": codecs, "levels": levels,
                  "warmup_s": args.warmup, "duration_s": args.duration, "cooldown_s": args.cooldown,
                  "stagger_ms": stagger_ms, "note": os.environ.get("GB_NOTE", "")}   # GB_NOTE: e.g. "irq pinned"
    with open(os.path.join(shm_dir, "env_info.json"), "w") as f:
        json.dump(env, f, indent=2, ensure_ascii=False, default=str)

    mon = SysMon(interval=args.sample_interval)
    mon.start()
    power = PowerSampler(cfg.get("power"))
    power.start()
    hooks = Hooks(cfg.get("hooks") or {}, {"GBENCH_RUN_ID": run_id, "GBENCH_PLATFORM": cfg["platform"],
                                           "GBENCH_MODE": mode, "GBENCH_SHM_DIR": shm_dir},
                  os.path.join(shm_dir, "hooks.log"))
    hooks.fire("run_start", codecs=",".join(codecs), levels=",".join(map(str, levels)))
    rows: list[dict[str, Any]] = []
    per_level_cmds = cfg.get("per_level_commands", {})
    lat_limit = cfg.get("saturation", {}).get("latency_p95_limit_ms", 250)
    fps_frac = cfg.get("saturation", {}).get("min_fps_fraction", 0.95)
    try:
        for codec in codecs:
            for n in levels:
                pipe, has = build_pipeline(cfg, mode, codec, n)
                zr = None
                if mode == "zone-alarm":
                    from .zone import ZoneRunner  # noqa: E402
                    zr = ZoneRunner(cfg, n)
                lvl = Level(pipe, n, has, post=post, zone=zr)
                state["level"] = lvl
                wd["label"] = f"{codec} N={n}"
                # + staggered start and ~1 s per branch for start-up (model load): 56 RB5 branches otherwise tripped it
                wd["deadline"] = time.monotonic() + args.warmup + args.duration + 60 + n * (stagger_ms / 1000 + 1.0)
                print(f"[{codec}] N={n}: warmup {args.warmup}s + measure {args.duration}s ...",
                      flush=True)
                try:
                    lvl.build()
                    res = lvl.run(args.warmup, args.duration, mon,
                                  on_measure_start=lambda: hooks.fire("measure_start", codec=codec, n=n),
                                  on_measure_end=lambda: hooks.fire("measure_end", codec=codec, n=n))
                    res.update(power_summary(
                        power.window(res["measure_start_unix"], res["measure_end_unix"]),
                        res.get("elapsed_s", args.duration), res.get("out_fps_total")))
                    wd["pending"] = dict(res, codec=codec, mode=mode, target_fps=target)   # in case stop() hangs
                except Exception as e:  # noqa: BLE001
                    res = {"n_streams": n, "errors": [str(e)]}
                finally:
                    lvl.stop()
                    state["level"] = None
                    wd["deadline"] = None
                    wd["pending"] = None
                if zr is not None:
                    res["zone_events"] = getattr(lvl, "zone_events", None)
                res["codec"] = codec
                res["mode"] = mode
                res["target_fps"] = target
                for k, cmd in per_level_cmds.items():
                    res[k] = pf.sh(cmd)
                res["stagger_ms"] = stagger_ms
                # zone-alarm: FPS alone does not prove the output is real (25.11: solid-green frames ran at full speed with
                # zero detections). zonealarm must have read every exported frame and, on the reference clip (people are
                # always in the zone), raised an alarm in some of them.
                if mode == "zone-alarm" and not res.get("errors"):
                    exported = (res.get("out_fps_total") or 0) * (res.get("elapsed_s") or 0)
                    zf = res.get("zone_frames") or 0
                    if res.get("zone_error"):
                        res["output_problem"] = f"zone_error: {res['zone_error']}"
                    elif exported and zf < 0.97 * exported:
                        res["output_problem"] = f"zonealarm read {zf} of {exported:.0f} exported frames"
                    elif not res.get("alarm_ratio") and cfg.get("zonealarm", {}).get("expect_alarm", True):
                        res["output_problem"] = "no alarm in any frame (empty detections?)"
                # "every stream keeps up": the SLOWEST stream must reach the target (not the mean of the streams)
                out_ps = res.get("out_fps_min_stream", res.get("out_fps_per_stream"))
                p95 = (res.get("latency_e2e_ms") or {}).get("p95")
                # In npu-only mode there is no real-time target: ok == no errors.
                if mode in REALTIME_MODES:
                    res["sustained"] = bool(
                        out_ps is not None and out_ps >= fps_frac * target
                        and (p95 is not None and p95 <= lat_limit) and not res.get("errors")
                        and not res.get("output_problem"))
                else:
                    res["sustained"] = not res.get("errors")
                rows.append(res)
                _print_row(res)
                with open(os.path.join(shm_dir, "summary.json"), "w") as f:
                    json.dump(rows, f, indent=2, ensure_ascii=False)
                _write_samples(mon, shm_dir)
                time.sleep(args.cooldown)
    finally:
        hooks.fire("run_end")
        power.stop()
        mon.stop()
        _write_samples(mon, shm_dir)
        _write_csv(rows, os.path.join(shm_dir, "summary.csv"))
        finish()
    _print_table(rows)
    print(f"\nresults: {out_dir}")
    return 0


def _flat(r: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in r.items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                out[f"{k}.{kk}"] = vv
        elif isinstance(v, list):
            out[k] = "; ".join(map(str, v))
        else:
            out[k] = v
    return out


def _write_csv(rows: list[dict[str, Any]], path: str) -> None:
    flat = [_flat(r) for r in rows]
    keys: list[str] = []
    for r in flat:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(flat)


def _write_samples(mon, shm_dir: str) -> None:
    with open(os.path.join(shm_dir, "samples.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_s", "cpu_total_pct", "proc_cores_used", "mem_used_mb", "temp_cpu_c",
                    "temp_npu_c", "temp_all_max_c", "freq_mhz", "cpu_cores_pct",
                    "arm_clock_mhz", "throttled", "fan_rpm"])
        for s in list(mon.samples):
            w.writerow([round(s.t, 2), round(s.cpu_total, 1), round(s.proc_cpu / 100, 2),
                        round(s.mem_used_mb), s.temp_cpu_max, s.temp_npu_max, s.temp_all_max,
                        round(s.freq_mhz), ";".join(f"{c:.0f}" for c in s.cpu_cores),
                        "" if s.arm_clock_mhz != s.arm_clock_mhz else round(s.arm_clock_mhz),
                        "" if s.throttled is None else hex(s.throttled),
                        "" if s.fan_rpm != s.fan_rpm else round(s.fan_rpm)])


def _print_row(r: dict[str, Any]) -> None:
    lat = (r.get("latency_e2e_ms") or {})
    print(f"   -> out {r.get('out_fps_per_stream')} fps/stream (min {r.get('out_fps_min_stream')}), "
          f"total {r.get('out_fps_total')}, drop {r.get('drop_ratio')}, p95 {lat.get('p95')} ms, "
          f"cpu {r.get('cpu_total_avg_pct')}%, T {r.get('temp_cpu_max_c')}C"
          f"{'  ERRORS: ' + str(r['errors']) if r.get('errors') else ''}"
          f"{'  OUTPUT: ' + r['output_problem'] if r.get('output_problem') else ''}", flush=True)


def _print_table(rows: list[dict[str, Any]]) -> None:
    hdr = ("codec", "N", "tgt", "out/str", "min/str", "total", "drop%", "p50", "p95", "p99",
           "cpu%", "busiest%", "T_cpu", "ok")
    print("\n" + " ".join(f"{h:>8}" for h in hdr))
    for r in rows:
        lat = r.get("latency_e2e_ms") or {}
        drop = r.get("drop_ratio")
        vals = (r.get("codec"), r.get("n_streams"), r.get("target_fps"),
                r.get("out_fps_per_stream"), r.get("out_fps_min_stream"), r.get("out_fps_total"),
                None if drop is None else round(100 * drop, 1), lat.get("p50"), lat.get("p95"),
                lat.get("p99"), r.get("cpu_total_avg_pct"), r.get("cpu_busiest_core_avg_pct"),
                r.get("temp_cpu_max_c"), "yes" if r.get("sustained") else "NO")
        print(" ".join(f"{('-' if v is None else v)!s:>8}" for v in vals))


def main() -> int:
    ap = argparse.ArgumentParser(prog="gbench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p0 = sub.add_parser("preflight")
    p0.add_argument("--config", required=True)
    p0.add_argument("--out")
    p1 = sub.add_parser("run")
    p1.add_argument("--config", required=True)
    p1.add_argument("--mode", choices=list(MODE_TEMPLATE), default="full-pipeline")
    p1.add_argument("--codec", choices=["h264", "h265", "h264sub", "h265sub", "both"], default="h264")
    p1.add_argument("--streams", default="1,2,4,6,8")
    p1.add_argument("--warmup", type=float, default=10)
    p1.add_argument("--duration", type=float, default=30)
    p1.add_argument("--cooldown", type=float, default=15)
    p1.add_argument("--sample-interval", type=float, default=0.5)
    p1.add_argument("--shm-dir", default="/dev/shm")
    p1.add_argument("--out-dir", default="results")
    p1.add_argument("--dry-run", action="store_true")
    for p in (p0, p1):
        p.add_argument("--sender-host")
        p.add_argument("--sender-port", type=int)
        p.add_argument("--model")
    args = ap.parse_args()
    return {"preflight": cmd_preflight, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
