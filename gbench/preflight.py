"""Step 0: environment snapshot -> env_info.json (what the article quotes as the test setup)."""
from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
from typing import Any


def sh(cmd: str, timeout: int = 15) -> str:
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return (r.stdout + r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"<error: {e}>"


def have_element(name: str) -> bool:
    return subprocess.run(f"gst-inspect-1.0 {name}", shell=True,
                          capture_output=True).returncode == 0


def collect(elements: list[str], extra_cmds: dict[str, str] | None = None) -> dict[str, Any]:
    info: dict[str, Any] = {
        "hostname": platform.node(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "os": next((l.split("=", 1)[1].strip('"') for l in sh("cat /etc/os-release").splitlines()
                    if l.startswith("PRETTY_NAME=")), ""),
        "cpu_count": os.cpu_count(),
        "cpu_model": sh("lscpu | grep -E 'Model name' | head -1 | cut -d: -f2").strip(),
        "mem_total_mb": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**20),
        "governor": sorted({open(p).read().strip() for p in
                            glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")}),
        "gstreamer": sh("gst-launch-1.0 --version | head -1"),
        "thermal_zones": sorted({open(p).read().strip() for p in
                                 glob.glob("/sys/class/thermal/thermal_zone*/type")}),
        "shm": {"exists": os.path.isdir("/dev/shm"),
                "free_mb": round(shutil.disk_usage("/dev/shm").free / 2**20)
                if os.path.isdir("/dev/shm") else None},
        "elements": {e: have_element(e) for e in elements},
    }
    for k, cmd in (extra_cmds or {}).items():
        info.setdefault("extra", {})[k] = sh(cmd)
    return info


def main_print(info: dict[str, Any]) -> None:
    print(json.dumps(info, indent=2, ensure_ascii=False))
