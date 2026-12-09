"""Mode `zone-alarm`: the pipeline ends with the vendors' own detection export (TAPPAS hailoexportfile on the RPi,
Qualcomm qtimlvdetection + qtimlmetaparser on the Rubik), one JSON file per camera in /dev/shm; the restricted-zone
check runs in a separate process, tools/zonealarm (C++, same code on both platforms), which writes alarm events as
JSON Lines. This module only starts/stops that process and reads its counters (no image analysis in Python).
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import shutil
import signal
import subprocess
import time
from typing import Any, Optional

DEFAULT_ZONE = [[0.20, 0.50], [0.80, 0.50], [0.80, 1.00], [0.20, 1.00]]   # camera-frame coordinates (0..1)


def _die_with_parent() -> None:
    """zonealarm gets SIGTERM if gbench dies (watchdog os._exit), so no orphan keeps reading /dev/shm."""
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except OSError:
        pass


def clean_stale() -> None:
    for d in glob.glob("/dev/shm/gbench_zone_*"):
        shutil.rmtree(d, ignore_errors=True)


def det_dir() -> str:
    return f"/dev/shm/gbench_zone_{os.getpid()}"


class ZoneRunner:
    def __init__(self, cfg: dict[str, Any], n: int) -> None:
        z = cfg.get("zonealarm", {})
        self.bin = os.path.expanduser(z.get("bin", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build", "zonealarm", "zonealarm")))
        self.zone = ";".join(f"{x},{y}" for x, y in z.get("zone", DEFAULT_ZONE))
        self.args = ["--conf", str(z.get("conf", 0.4)), "--src-aspect", str(z.get("src_aspect", 16 / 9)),
                     "--repeat", str(z.get("repeat_s", 1.0)), "--hold", str(z.get("hold_s", 1.0)),
                     *[str(a) for a in z.get("extra_args", [])]]
        self.fifo = bool(z.get("fifo", False))      # binary raw-tensor input (RB5): a FIFO per camera instead of a growing file
        self.dir = det_dir()
        self.files = [os.path.join(self.dir, f"det{i}.json") for i in range(n)]
        self.stats_path = os.path.join(self.dir, "zone_stats.json")
        self.events_path = os.path.join(self.dir, "zone_events.jsonl")
        self.p: Optional[subprocess.Popen] = None

    def start(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        for f in self.files:
            if self.fifo:
                os.mkfifo(f)            # raw tensors are far too big to keep in files (~170 KB per frame per camera)
            else:
                open(f, "w").close()    # zonealarm opens (follows) them before the pipeline starts writing
        self.p = subprocess.Popen([self.bin, "--zone", self.zone, *self.args, "--stats", self.stats_path, *self.files],
                                  stdout=open(self.events_path, "w"), preexec_fn=_die_with_parent)
        time.sleep(0.2)
        if self.p.poll() is not None:
            raise RuntimeError(f"zonealarm exited at start (rc={self.p.returncode}): {self.bin}")

    def reset(self) -> None:
        if self.p is not None:
            self.p.send_signal(signal.SIGUSR1)

    def read(self) -> dict[str, Any]:
        """Counters since the last reset, summed over cameras."""
        if self.p is None or self.p.poll() is not None:
            return {"zone_error": "zonealarm not running"}
        try:
            os.remove(self.stats_path)
        except FileNotFoundError:
            pass
        self.p.send_signal(signal.SIGUSR2)
        t_end = time.monotonic() + 3
        while not os.path.exists(self.stats_path) and time.monotonic() < t_end:
            time.sleep(0.05)
        try:
            cams = json.load(open(self.stats_path))
        except (OSError, ValueError) as e:
            return {"zone_error": repr(e)}
        fr = sum(c["frames"] for c in cams)
        al = sum(c["alarm_frames"] for c in cams)
        step = sum(c["step_ms_avg"] * c["frames"] for c in cams) / fr if fr else None
        return {"zone_frames": fr, "alarm_frames": al, "alarm_ratio": round(al / fr, 4) if fr else None,
                "zone_step_ms": round(step, 4) if step is not None else None,
                "zone_frames_per_camera": [c["frames"] for c in cams]}

    def stop(self) -> int:
        """Returns the number of alarm events written (enter / still / leave)."""
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(3)
            except subprocess.TimeoutExpired:
                self.p.kill()
        try:
            n_ev = sum(1 for _ in open(self.events_path))
        except OSError:
            n_ev = 0
        shutil.rmtree(self.dir, ignore_errors=True)     # detection JSON grows ~10 KB per frame on the RPi
        return n_ev
