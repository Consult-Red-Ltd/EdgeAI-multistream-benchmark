"""Saturation runner: N parallel GStreamer branches in ONE process / ONE pipeline.

Measurement points (pad probes on the *src* pad of the elements named in the config template):

    parse{i}  compressed frame leaves the parser          -> t_in   (frames delivered by the sender)
    dec{i}    decoded frame leaves the decoder            -> t_dec
    pre{i}    frame in model format leaves preprocessing  -> t_pre
    inf{i}    inference result leaves the NPU element     -> t_out  (= "result")

Per-frame latency is matched through the buffer PTS (preserved by parsers/decoders/converters).
Frames dropped by the `leaky=downstream` queue simply never reach t_out, so
    drop_ratio = 1 - out_frames / dec_frames
Probes are deliberately trivial (one dict write / counter) to keep their own CPU cost negligible;
no per-buffer logging to disk is done during a run.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402

from .stats import summarize  # noqa: E402
from .sysmon import SysMon  # noqa: E402

POINTS = ("parse", "dec", "pre", "inf", "det")   # det: end of the detection export (mode zone-alarm)


def _or_all(xs: list[int]) -> int:
    """Bitwise OR of RPi get_throttled samples (any flag seen during the window)."""
    out = 0
    for x in xs:
        out |= x
    return out
_NONE = Gst.CLOCK_TIME_NONE


@dataclass
class StreamCounters:
    count: dict[str, int] = field(default_factory=lambda: {p: 0 for p in POINTS})
    # pts -> monotonic ns at the previous point of the chain
    t_in: dict[int, int] = field(default_factory=dict)
    t_dec: dict[int, int] = field(default_factory=dict)
    t_pre: dict[int, int] = field(default_factory=dict)
    t_inf: dict[int, int] = field(default_factory=dict)               # zone-alarm: NPU out, waiting for det
    lat_e2e: list[float] = field(default_factory=list)
    lat_dec: list[float] = field(default_factory=list)
    lat_pre: list[float] = field(default_factory=list)
    lat_inf: list[float] = field(default_factory=list)
    lat_det_e2e: list[float] = field(default_factory=list)            # zone-alarm: parser -> detections exported
    lat_det: list[float] = field(default_factory=list)                # zone-alarm: NPU out -> detections exported
    # full-alarm mode: appsink + zone-alarm post-processing in Python
    t_post: dict[int, tuple[int, int]] = field(default_factory=dict)   # pts -> (t_in, t_npu_out)
    post_count: int = 0
    alarm_frames: int = 0
    lat_alarm: list[float] = field(default_factory=list)              # parser -> alarm decision
    lat_post: list[float] = field(default_factory=list)               # NPU output -> alarm decision
    recording: bool = False

    def reset(self) -> None:
        for p in POINTS:
            self.count[p] = 0
        for d in (self.t_in, self.t_dec, self.t_pre, self.t_post, self.t_inf):
            d.clear()
        for l in (self.lat_e2e, self.lat_dec, self.lat_pre, self.lat_inf, self.lat_alarm, self.lat_post,
                  self.lat_det_e2e, self.lat_det):
            l.clear()
        self.post_count = 0
        self.alarm_frames = 0


class Level:
    """One (codec, N) measurement: build pipeline -> warmup -> measure -> teardown."""

    def __init__(self, pipeline_str: str, n: int, names: dict[str, bool], post=None, zone=None) -> None:
        self.n = n
        self.pipeline_str = pipeline_str
        self.pipeline: Optional[Gst.Pipeline] = None
        self.streams = [StreamCounters() for _ in range(n)]
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._has = names
        self.post = post            # gbench.postprocess.ZoneAlarm or None
        self.zone = zone            # gbench.zone.ZoneRunner (mode zone-alarm) or None
        self._hailo = None
        if post is not None and post.kind.startswith("hailo"):
            import hailo  # TAPPAS python binding (RPi)
            self._hailo = hailo

    # -- probes -----------------------------------------------------------------------------
    def _make_probe(self, i: int, point: str):
        sc = self.streams[i]

        def probe(pad: Gst.Pad, info: Gst.PadProbeInfo) -> Gst.PadProbeReturn:
            buf = info.get_buffer()
            if buf is None:
                return Gst.PadProbeReturn.OK
            now = time.monotonic_ns()
            sc.count[point] += 1
            pts = buf.pts
            if pts == _NONE:
                return Gst.PadProbeReturn.OK
            if point == "parse":
                sc.t_in[pts] = now
            elif point == "dec":
                sc.t_dec[pts] = now
            elif point == "pre":
                sc.t_pre[pts] = now
            elif point == "det" and sc.recording:
                t_in = sc.t_in.pop(pts, None)
                t_inf = sc.t_inf.pop(pts, None)
                if t_in is not None:
                    sc.lat_det_e2e.append((now - t_in) / 1e6)
                if t_inf is not None:
                    sc.lat_det.append((now - t_inf) / 1e6)
            elif point == "inf" and sc.recording:
                # with a det point downstream the parser timestamp is still needed there
                t_in = sc.t_in.get(pts) if self._has.get("det") else sc.t_in.pop(pts, None)
                if self._has.get("det"):
                    sc.t_inf[pts] = now
                t_dec = sc.t_dec.pop(pts, None)
                t_pre = sc.t_pre.pop(pts, None)
                if t_in is not None:
                    sc.lat_e2e.append((now - t_in) / 1e6)
                if t_in is not None and t_dec is not None:
                    sc.lat_dec.append((t_dec - t_in) / 1e6)
                if t_dec is not None and t_pre is not None:
                    sc.lat_pre.append((t_pre - t_dec) / 1e6)
                if t_pre is not None:
                    sc.lat_inf.append((now - t_pre) / 1e6)
                if self.post is not None and t_in is not None:
                    sc.t_post[pts] = (t_in, now)
            return Gst.PadProbeReturn.OK

        return probe

    def _prune(self, horizon_s: float = 5.0) -> None:
        """Dropped frames leave stale timestamps behind; keep the dicts bounded."""
        limit = time.monotonic_ns() - int(horizon_s * 1e9)
        for sc in self.streams:
            for d in (sc.t_in, sc.t_dec, sc.t_pre, sc.t_post, sc.t_inf):
                if len(d) > 200:
                    for k in [k for k, v in list(d.items()) if v < limit]:
                        d.pop(k, None)

    # -- lifecycle --------------------------------------------------------------------------
    def build(self) -> None:
        if self.zone is not None:
            self.zone.start()       # the per-camera detection files must exist (and be followed) first
        self.pipeline = Gst.parse_launch(self.pipeline_str)
        for i in range(self.n):
            for point in POINTS:
                el = self.pipeline.get_by_name(f"{point}{i}")
                if el is None:
                    continue
                pad = el.get_static_pad("src")
                if pad is not None:
                    pad.add_probe(Gst.PadProbeType.BUFFER, self._make_probe(i, point))
            if self.post is not None:
                sink = self.pipeline.get_by_name(f"sink{i}")
                if sink is None or sink.get_factory().get_name() != "appsink":
                    raise RuntimeError("full-alarm mode needs `appsink name=sink{i}` at the end of the template")
                sink.set_property("emit-signals", True)
                sink.connect("new-sample", self._make_post_cb(i))

    def _zone_stats(self):
        """(frames, proc_ns) summed over the gbzonefilter elements, or None when the pipeline has none."""
        if self.post is None or not self.post.kind.startswith("native"):
            return None
        fr = ns = 0
        for i in range(self.n):
            el = self.pipeline.get_by_name(f"zone{i}")
            if el is None:
                return None
            fr += el.get_property("frames")
            ns += el.get_property("proc-ns")
        return fr, ns

    def _make_post_cb(self, i: int):
        sc = self.streams[i]

        def on_sample(sink):
            sample = sink.emit("pull-sample")
            if sample is None:
                return Gst.FlowReturn.OK
            t0 = time.monotonic_ns()
            try:
                alarm, _n = self.post.process(i, sample, Gst, self._hailo)
            except Exception as e:  # noqa: BLE001 - a decoder bug must not kill the level silently
                if len(self.errors) < 5:
                    self.errors.append(f"postprocess sink{i}: {e!r}")
                return Gst.FlowReturn.OK
            t1 = time.monotonic_ns()
            sc.post_count += 1
            if sc.recording:
                sc.alarm_frames += int(alarm)
                pair = sc.t_post.pop(sample.get_buffer().pts, None)
                if pair is not None:
                    sc.lat_alarm.append((t1 - pair[0]) / 1e6)
                    sc.lat_post.append((t1 - pair[1]) / 1e6)
            return Gst.FlowReturn.OK

        return on_sample

    def _poll_bus(self) -> None:
        bus = self.pipeline.get_bus()
        while True:
            msg = bus.timed_pop_filtered(
                0, Gst.MessageType.ERROR | Gst.MessageType.WARNING | Gst.MessageType.EOS)
            if msg is None:
                return
            if msg.type == Gst.MessageType.ERROR:
                err, dbg = msg.parse_error()
                self.errors.append(f"{msg.src.get_name()}: {err.message} ({dbg})")
            elif msg.type == Gst.MessageType.WARNING:
                w, _ = msg.parse_warning()
                if len(self.warnings) < 20:
                    self.warnings.append(f"{msg.src.get_name()}: {w.message}")
            elif msg.type == Gst.MessageType.EOS:
                self.errors.append(f"{msg.src.get_name()}: unexpected EOS")

    def run(self, warmup: float, duration: float, sysmon: SysMon,
            on_measure_start=None, on_measure_end=None) -> dict[str, Any]:
        """on_measure_start/on_measure_end: optional callables fired at the window edges (hooks)."""
        assert self.pipeline is not None
        # GB_STAGGER_MS=<ms>: open the camera sources one by one (decoder sessions are then created sequentially)
        stagger_ms = int(os.environ.get("GB_STAGGER_MS", "0") or 0)
        srcs = [self.pipeline.get_by_name(f"rtspsrc{i}") for i in range(self.n)] if stagger_ms else []
        for el in srcs:
            if el is not None:
                el.set_locked_state(True)
        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            self._poll_bus()
            raise RuntimeError(f"pipeline failed to start: {self.errors}")
        for el in srcs:
            if el is not None:
                time.sleep(stagger_ms / 1000.0)
                el.set_locked_state(False)
                el.sync_state_with_parent()
                self._poll_bus()
        # `valve name=gate{i} drop=true` in front of a timestamp-less cross-camera batcher (Qualcomm qtibatch takes the
        # oldest queued frame of every camera, so a camera that started earlier keeps its head start as a permanent
        # backlog = latency): open all gates at once, a few seconds after the last camera started (GOP = 1 s)
        gates = [g for g in (self.pipeline.get_by_name(f"gate{i}") for i in range(self.n)) if g is not None]
        if gates:
            t_open = time.monotonic() + float(os.environ.get("GB_GATE_DELAY_S", "3"))
            while time.monotonic() < t_open:
                time.sleep(0.1)
                self._poll_bus()
            for g in gates:
                g.set_property("drop", False)
        t_end = time.monotonic() + warmup
        while time.monotonic() < t_end:
            time.sleep(0.25)
            self._poll_bus()
            self._prune()
        # ---- measurement window
        if on_measure_start:
            on_measure_start()
        for sc in self.streams:
            sc.reset()
            sc.recording = True
        zbase = self._zone_stats()
        if self.zone is not None:
            self.zone.reset()
        t0_unix = time.time()
        t0_wall = time.monotonic()
        t0_mon = sysmon.now()
        t_end = t0_wall + duration
        while time.monotonic() < t_end:
            time.sleep(0.25)
            self._poll_bus()
            self._prune()
        elapsed = time.monotonic() - t0_wall
        t1_mon = sysmon.now()
        for sc in self.streams:
            sc.recording = False
        t1_unix = time.time()
        snap = [dict(sc.count, post=sc.post_count) for sc in self.streams]
        zend = self._zone_stats()
        zres = self.zone.read() if self.zone is not None else None
        if on_measure_end:
            on_measure_end()
        result = self._collect(snap, elapsed, sysmon.window(t0_mon, t1_mon))
        if zres is not None:
            result.update(zres)
        if zend is not None and zbase is not None and zend[0] > zbase[0]:
            # time the C element itself spends per frame (decode + zone test), summed over all branches
            result["post_step_ms"] = round((zend[1] - zbase[1]) / (zend[0] - zbase[0]) / 1e6, 4)
        # wall-clock window (UTC, NTP) - lets external logs (power meter, sender monitor) be joined later
        result["measure_start_unix"] = round(t0_unix, 3)
        result["measure_end_unix"] = round(t1_unix, 3)
        return result

    def stop(self) -> None:
        if self.pipeline is not None:
            # hailonet pushes its output from an internal thread. At set_state(NULL) the downstream elements are shut
            # down first, and a buffer still being pushed can reach TAPPAS hailofilter while its pads are deactivated:
            # hailofilter builds a std::string from gst_pad_get_stream_id() == NULL and the process aborts
            # (std::logic_error, ~1 in 5 zone-alarm runs, always at teardown; caught in gdb on 2026-11-29). Stopping
            # the producer first removes the race (16/16 runs clean; with the plain teardown one run also hung).
            # Note: HailoRT 5.5 + Hailo-10H keeps ~0.5-1 MB of device RAM per hailonet per start/stop with either
            # teardown order; multi-context models slow down as it accumulates - power-cycle the module between series.
            # (all hailonet elements, whatever their name: with cross-camera batching there is one shared `npu`)
            it = self.pipeline.iterate_elements()
            hailonets = []
            while True:
                ok, el = it.next()
                if ok != Gst.IteratorResult.OK:
                    break
                if el.get_factory() is not None and el.get_factory().get_name() == "hailonet":
                    hailonets.append(el)
            for el in hailonets:
                el.set_state(Gst.State.NULL)
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
        if self.zone is not None:
            self.zone_events = self.zone.stop()

    # -- results ----------------------------------------------------------------------------
    def _collect(self, snap: list[dict[str, int]], elapsed: float, samples) -> dict[str, Any]:
        def per_stream_fps(point: str) -> list[float]:
            return [s[point] / elapsed for s in snap]

        res: dict[str, Any] = {"n_streams": self.n, "elapsed_s": round(elapsed, 2)}
        for point, key in (("parse", "in"), ("dec", "dec"), ("pre", "pre"), ("inf", "out")):
            if not self._has.get(point):
                continue
            fps = per_stream_fps(point)
            res[f"{key}_fps_per_stream"] = round(sum(fps) / len(fps), 3)
            res[f"{key}_fps_min_stream"] = round(min(fps), 3)
            res[f"{key}_fps_total"] = round(sum(fps), 3)
        tot_dec = sum(s["dec"] for s in snap)
        tot_out = sum(s["inf"] for s in snap)
        ref = tot_dec if self._has.get("dec") else (sum(s["parse"] for s in snap) or None)
        res["drop_ratio"] = round(1 - tot_out / ref, 4) if ref else None

        def merged(attr: str) -> list[float]:
            return [x for sc in self.streams for x in getattr(sc, attr)]

        for attr, name in (("lat_e2e", "latency_e2e_ms"), ("lat_dec", "stage_decode_ms"),
                           ("lat_pre", "stage_queue_preprocess_ms"), ("lat_inf", "stage_infer_ms")):
            s = summarize(merged(attr))
            res[name] = {k: (None if isinstance(v, float) and math.isnan(v) else round(v, 2))
                         for k, v in s.items()}

        if self._has.get("det"):
            # zone-alarm: the pipeline output is the exported detections (zonealarm reads them in another process)
            for k in ("out_fps_per_stream", "out_fps_min_stream", "out_fps_total"):
                res["npu_" + k] = res.get(k)
            df = per_stream_fps("det")
            res["out_fps_per_stream"] = round(sum(df) / len(df), 3)
            res["out_fps_min_stream"] = round(min(df), 3)
            res["out_fps_total"] = round(sum(df), 3)
            tot_det = sum(s["det"] for s in snap)
            res["drop_ratio"] = round(1 - tot_det / ref, 4) if ref else None
            res["latency_npu_e2e_ms"] = res["latency_e2e_ms"]
            for attr, name in (("lat_det_e2e", "latency_e2e_ms"), ("lat_det", "stage_export_ms")):
                st = summarize(merged(attr))
                res[name] = {k: (None if isinstance(v, float) and math.isnan(v) else round(v, 2)) for k, v in st.items()}

        if self.post is not None:
            # the application output is the alarm decision: it becomes "out" (sustained criterion, drops, e2e)
            for k in ("out_fps_per_stream", "out_fps_min_stream", "out_fps_total"):
                res["npu_" + k] = res.get(k)
            pf = per_stream_fps("post")
            res["out_fps_per_stream"] = round(sum(pf) / len(pf), 3)
            res["out_fps_min_stream"] = round(min(pf), 3)
            res["out_fps_total"] = round(sum(pf), 3)
            tot_post = sum(s["post"] for s in snap)
            res["drop_ratio"] = round(1 - tot_post / ref, 4) if ref else None
            res["latency_npu_e2e_ms"] = res["latency_e2e_ms"]
            for attr, name in (("lat_alarm", "latency_e2e_ms"), ("lat_post", "stage_post_ms")):
                st = summarize(merged(attr))
                res[name] = {k: (None if isinstance(v, float) and math.isnan(v) else round(v, 2)) for k, v in st.items()}
            al = sum(sc.alarm_frames for sc in self.streams)
            res["alarm_frames"] = al
            res["alarm_ratio"] = round(al / tot_post, 4) if tot_post else None
            res["postprocess"] = self.post.kind

        def avg(xs):
            xs = [x for x in xs if not math.isnan(x)]
            return round(sum(xs) / len(xs), 2) if xs else None

        res["cpu_total_avg_pct"] = avg([s.cpu_total for s in samples])
        res["cpu_total_max_pct"] = max((s.cpu_total for s in samples), default=None)
        ncores = len(samples[0].cpu_cores) if samples else 0
        res["cpu_cores"] = ncores
        res["cpu_busiest_core_avg_pct"] = (
            avg([max(s.cpu_cores) for s in samples]) if ncores else None)
        res["process_cpu_cores_used"] = avg([s.proc_cpu / 100.0 for s in samples])
        res["mem_used_mb_max"] = max((s.mem_used_mb for s in samples), default=None)
        res["temp_cpu_max_c"] = max((s.temp_cpu_max for s in samples
                                     if not math.isnan(s.temp_cpu_max)), default=None)
        res["temp_npu_max_c"] = max((s.temp_npu_max for s in samples
                                     if not math.isnan(s.temp_npu_max)), default=None)
        res["freq_mhz_avg"] = avg([s.freq_mhz for s in samples])
        # RPi only (vcgencmd): real ARM clock and throttle flags inside the measurement window
        arm = [s.arm_clock_mhz for s in samples if not math.isnan(getattr(s, "arm_clock_mhz", float("nan")))]
        res["arm_clock_mhz_avg"] = avg(arm)
        res["arm_clock_mhz_min"] = round(min(arm)) if arm else None
        thr = [s.throttled for s in samples if getattr(s, "throttled", None) is not None]
        res["throttled_or"] = hex(_or_all(thr)) if thr else None
        fans = [s.fan_rpm for s in samples if not math.isnan(getattr(s, "fan_rpm", float("nan")))]
        res["fan_rpm_avg"] = avg(fans)
        res["errors"] = self.errors[:5]
        res["warnings"] = self.warnings[:5]
        return res
