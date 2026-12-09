"""Background system sampler: CPU (total, per-core, this process), RAM, temperatures, CPU freq.

Reads /proc and /sys directly (no psutil) so the same code runs unchanged on Raspberry Pi OS
and on Ubuntu for Qualcomm. Samples are kept in memory and flushed to /dev/shm by the runner.
"""
from __future__ import annotations

import glob
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

_CLK_TCK = os.sysconf("SC_CLK_TCK")


def _read(path: str) -> Optional[str]:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _cpu_times() -> dict[str, tuple[int, int]]:
    """{'cpu': (busy, total), 'cpu0': ...} jiffies from /proc/stat."""
    out: dict[str, tuple[int, int]] = {}
    txt = _read("/proc/stat") or ""
    for line in txt.splitlines():
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        vals = [int(x) for x in parts[1:9]]  # user nice system idle iowait irq softirq steal
        idle = vals[3] + vals[4]
        total = sum(vals)
        out[parts[0]] = (total - idle, total)
    return out


def _proc_jiffies() -> int:
    txt = _read("/proc/self/stat") or ""
    # comm may contain spaces/parens: split after the last ')'
    rest = txt.rsplit(")", 1)[-1].split()
    return int(rest[11]) + int(rest[12])  # utime + stime


def _mem_used_mb() -> float:
    info: dict[str, int] = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        info[k] = int(v.split()[0])
    return (info.get("MemTotal", 0) - info.get("MemAvailable", 0)) / 1024.0


def _thermal() -> dict[str, float]:
    """{zone_type: max °C} (several zones can share a type on Qualcomm)."""
    temps: dict[str, float] = {}
    for zone in glob.glob("/sys/class/thermal/thermal_zone*"):
        t = _read(zone + "/type")
        raw = _read(zone + "/temp")
        if t is None or raw is None:
            continue
        try:
            c = int(raw) / 1000.0
        except ValueError:
            continue
        if c > -50:
            temps[t] = max(c, temps.get(t, -1e9))
    return temps


def _freq_mhz() -> float:
    vals = []
    for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        v = _read(p)
        if v and v.isdigit():
            vals.append(int(v) / 1000.0)
    return sum(vals) / len(vals) if vals else float("nan")


# --- Raspberry Pi only (added 2026-11-28, review B2): scaling_cur_freq is the REQUESTED clock and hides firmware
# throttling, so also sample the real ARM clock and the throttle flags via vcgencmd, plus the fan tach. Elsewhere
# (Qualcomm) vcgencmd is absent and these stay NaN / None.
_VCGENCMD = next((p for p in ("/usr/bin/vcgencmd", "/bin/vcgencmd") if os.path.exists(p)), None)


def _vcgencmd(arg: str) -> Optional[str]:
    if not _VCGENCMD:
        return None
    import subprocess
    try:
        return subprocess.run([_VCGENCMD, *arg.split()], capture_output=True, text=True, timeout=1).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _arm_clock_mhz() -> float:
    out = _vcgencmd("measure_clock arm")          # "frequency(0)=2400033792"
    try:
        return int(out.split("=")[1]) / 1e6 if out else float("nan")
    except (IndexError, ValueError):
        return float("nan")


def _throttled() -> Optional[int]:
    out = _vcgencmd("get_throttled")              # "throttled=0x0"
    try:
        return int(out.split("=")[1], 16) if out else None
    except (IndexError, ValueError):
        return None


def _fan_rpm() -> float:
    for p in glob.glob("/sys/class/hwmon/hwmon*/fan1_input"):
        v = _read(p)
        if v and v.isdigit():
            return float(v)
    return float("nan")


@dataclass
class Sample:
    t: float                      # seconds since sampler start (monotonic)
    cpu_total: float              # % of all cores
    cpu_cores: list[float]        # % per core
    proc_cpu: float               # % of ONE core used by this process (100 = one full core)
    mem_used_mb: float
    temp_cpu_max: float
    temp_npu_max: float
    temp_all_max: float
    freq_mhz: float
    temps: dict[str, float] = field(default_factory=dict)
    arm_clock_mhz: float = float("nan")   # RPi: real clock (vcgencmd), NaN elsewhere
    throttled: Optional[int] = None       # RPi: get_throttled bit field, None elsewhere
    fan_rpm: float = float("nan")


def _classify(temps: dict[str, float]) -> tuple[float, float, float]:
    nan = float("nan")
    cpu = [v for k, v in temps.items() if "cpu" in k.lower()]
    npu = [v for k, v in temps.items() if any(s in k.lower() for s in ("nsp", "npu", "hailo"))]
    return (max(cpu) if cpu else nan, max(npu) if npu else nan,
            max(temps.values()) if temps else nan)


class SysMon:
    def __init__(self, interval: float = 0.5) -> None:
        self.interval = interval
        self.samples: list[Sample] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._t0 = time.monotonic()

    def start(self) -> None:
        self._t0 = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="sysmon", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        prev = _cpu_times()
        prev_proc = _proc_jiffies()
        prev_t = time.monotonic()
        while not self._stop.wait(self.interval):
            now = time.monotonic()
            cur = _cpu_times()
            cur_proc = _proc_jiffies()
            dt = now - prev_t

            def pct(k: str) -> float:
                b0, t0 = prev.get(k, (0, 0))
                b1, t1 = cur.get(k, (0, 0))
                return 100.0 * (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0

            cores = sorted((k for k in cur if k != "cpu"), key=lambda s: int(s[3:]))
            temps = _thermal()
            c, n, a = _classify(temps)
            s = Sample(
                t=now - self._t0,
                cpu_total=pct("cpu"),
                cpu_cores=[pct(k) for k in cores],
                proc_cpu=100.0 * (cur_proc - prev_proc) / _CLK_TCK / dt if dt > 0 else 0.0,
                mem_used_mb=_mem_used_mb(),
                temp_cpu_max=c, temp_npu_max=n, temp_all_max=a,
                freq_mhz=_freq_mhz(), temps=temps,
                arm_clock_mhz=_arm_clock_mhz(), throttled=_throttled(), fan_rpm=_fan_rpm(),
            )
            with self._lock:
                self.samples.append(s)
            prev, prev_proc, prev_t = cur, cur_proc, now

    def window(self, t_from: float, t_to: float) -> list[Sample]:
        with self._lock:
            return [s for s in self.samples if t_from <= s.t <= t_to]

    def now(self) -> float:
        return time.monotonic() - self._t0
