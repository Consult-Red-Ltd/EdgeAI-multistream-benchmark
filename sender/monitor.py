#!/usr/bin/env python3
"""Sender health log: proves the sender was NOT the bottleneck during a measurement window.

    nohup python3 monitor.py --out logs/sender_monitor.csv &      # on the sender machine

One CSV row per second (UTC unix time, NTP-synced like the boards):
    unix_time, cpu_pct, load1, ffmpeg_procs, mediamtx_up, tx_mbps, rx_mbps, iface
Join it with the measurement windows afterwards:
    python analysis/attach_external.py sender sender_monitor.csv
"""
import argparse
import csv
import os
import time


def cpu_times():
    v = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
    idle = v[3] + v[4]
    return sum(v) - idle, sum(v)


def net_bytes(iface):
    for line in open("/proc/net/dev"):
        if line.strip().startswith(iface + ":"):
            f = line.split(":", 1)[1].split()
            return int(f[0]), int(f[8])
    return 0, 0


def default_iface():
    for line in open("/proc/net/route").readlines()[1:]:
        f = line.split()
        if f[1] == "00000000":
            return f[0]
    return "eth0"


def procs():
    ff, mtx = 0, 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            comm = open(f"/proc/{pid}/comm").read().strip()
        except OSError:
            continue
        ff += comm == "ffmpeg"
        mtx += comm == "mediamtx"
    return ff, mtx > 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="logs/sender_monitor.csv")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--iface", default=None)
    a = ap.parse_args()
    iface = a.iface or default_iface()
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    new = not os.path.exists(a.out)
    f = open(a.out, "a", newline="")
    w = csv.writer(f)
    if new:
        w.writerow(["unix_time", "cpu_pct", "load1", "ffmpeg_procs", "mediamtx_up", "tx_mbps", "rx_mbps", "iface"])
    b0, t0 = cpu_times()
    rx0, tx0 = net_bytes(iface)
    tp = time.monotonic()
    while True:
        time.sleep(a.interval)
        b1, t1 = cpu_times()
        rx1, tx1 = net_bytes(iface)
        now = time.monotonic()
        dt = now - tp
        ff, up = procs()
        w.writerow([f"{time.time():.3f}", round(100 * (b1 - b0) / max(t1 - t0, 1), 1),
                    open("/proc/loadavg").read().split()[0], ff, int(up),
                    round((tx1 - tx0) * 8 / dt / 1e6, 2), round((rx1 - rx0) * 8 / dt / 1e6, 2), iface])
        f.flush()
        b0, t0, rx0, tx0, tp = b1, t1, rx1, tx1, now


if __name__ == "__main__":
    main()
