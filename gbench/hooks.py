"""Measurement-window hooks and optional live power sampling.

Two ways to bring in an external instrument (power meter, sender monitor, logic analyser ...):

1. Hooks - shell commands run at fixed points of every run (config section `hooks`):

       hooks:
         run_start:     "..."   # once, before the first level
         measure_start: "..."   # each level, right when the measurement window opens (after warm-up)
         measure_end:   "..."   # each level, right when the window closes
         run_end:       "..."   # once, after the last level
         timeout_s: 10          # per command; a hook never aborts the benchmark

   Each command gets these environment variables:
       GBENCH_EVENT, GBENCH_RUN_ID, GBENCH_PLATFORM, GBENCH_MODE, GBENCH_CODEC, GBENCH_N,
       GBENCH_UNIX_TIME (float seconds, UTC), GBENCH_SHM_DIR
   Example: start/stop a USB meter logger, or drop a marker into its log.
   Command output is appended to hooks.log in the results directory.

2. Wall-clock window - every level also records `measure_start_unix` / `measure_end_unix` (UTC seconds,
   NTP-synced hosts). Any external log with timestamps (meter app export, sender monitor) can be joined
   afterwards with analysis/attach_external.py - no hook needed.

Live power (config section `power`, optional):

       power:
         sample_cmd: "my_meter_read --watts"   # prints ONE number (watts) to stdout
         interval_s: 1.0

   It is polled in its own thread (a slow meter never delays the CPU sampler); the level summary then
   gets power_w_avg / power_w_max / energy_j / fps_per_watt. Without it those fields stay null.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any, Optional

EVENTS = ("run_start", "measure_start", "measure_end", "run_end")


class Hooks:
    def __init__(self, cfg: dict[str, Any], base_env: dict[str, str], log_path: str) -> None:
        self.cmds = {e: cfg.get(e) for e in EVENTS if cfg.get(e)}
        self.timeout = float(cfg.get("timeout_s", 10))
        self.base_env = base_env
        self.log_path = log_path

    def fire(self, event: str, **extra: Any) -> None:
        cmd = self.cmds.get(event)
        if not cmd:
            return
        env = dict(os.environ)
        env.update(self.base_env)
        env.update({"GBENCH_EVENT": event, "GBENCH_UNIX_TIME": f"{time.time():.3f}"})
        env.update({f"GBENCH_{k.upper()}": str(v) for k, v in extra.items()})
        try:
            p = subprocess.run(cmd, shell=True, env=env, capture_output=True, text=True, timeout=self.timeout)
            out = (p.stdout + p.stderr).strip()
            status = f"rc={p.returncode}"
        except subprocess.TimeoutExpired:
            out, status = "", f"timeout after {self.timeout}s"
        with open(self.log_path, "a") as f:
            f.write(f"{time.time():.3f} {event} {extra} {status} {out[:500]}\n")


class PowerSampler:
    """Polls `sample_cmd` (prints watts) in a background thread; samples are (unix_time, watts)."""

    def __init__(self, cfg: Optional[dict[str, Any]]) -> None:
        cfg = cfg or {}
        self.cmd: Optional[str] = cfg.get("sample_cmd")
        self.interval = float(cfg.get("interval_s", 1.0))
        self.samples: list[tuple[float, float]] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        return bool(self.cmd)

    def start(self) -> None:
        if not self.enabled:
            return
        self._thread = threading.Thread(target=self._run, name="power", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        while not self._stop.is_set():
            t = time.time()
            try:
                out = subprocess.run(self.cmd, shell=True, capture_output=True, text=True, timeout=5).stdout
                w = float(out.strip().split()[0])
                with self._lock:
                    self.samples.append((t, w))
            except (subprocess.TimeoutExpired, ValueError, IndexError):
                pass
            self._stop.wait(max(0.0, self.interval - (time.time() - t)))

    def window(self, t0: float, t1: float) -> list[float]:
        with self._lock:
            return [w for t, w in self.samples if t0 <= t <= t1]


def power_summary(watts: list[float], seconds: float, fps_total: Optional[float]) -> dict[str, Any]:
    if not watts:
        return {"power_w_avg": None, "power_w_max": None, "energy_j": None, "fps_per_watt": None,
                "power_source": None}
    avg = sum(watts) / len(watts)
    return {"power_w_avg": round(avg, 3), "power_w_max": round(max(watts), 3),
            "energy_j": round(avg * seconds, 1),
            "fps_per_watt": round(fps_total / avg, 3) if fps_total and avg > 0 else None,
            "power_source": "sample_cmd"}
