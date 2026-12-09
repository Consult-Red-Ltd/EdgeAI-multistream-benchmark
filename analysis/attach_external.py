#!/usr/bin/env python
"""Join any timestamped external log (power meter export, sender monitor, ...) to the measurement windows.

    python analysis/attach_external.py <name> <log.csv> [--time-col unix_time] [--offset-s 0]

<log.csv> needs a column with UTC unix seconds (default `unix_time`; ISO-8601 strings are accepted too) and
numeric columns. For every level in results/**/summary.json the rows whose time falls inside
[measure_start_unix, measure_end_unix] are averaged (mean / max per numeric column) and written next to it as
external_<name>.json: {"<codec>/<N>": {"<col>_mean": .., "<col>_max": .., "rows": ..}}.
--offset-s shifts the log's clock (meter clock not NTP-synced: offset = true_time - meter_time).

Power meter workflow (no live integration needed): log the meter on any device with timestamps, export CSV
with columns unix_time,watts, then:  attach_external.py power meter.csv
Sender health (sender/monitor.py):  attach_external.py sender sender_monitor.csv   -> external_sender.json
"""
import argparse
import csv
import datetime as dt
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "..", "results")


def parse_t(v: str) -> float:
    try:
        return float(v)
    except ValueError:
        t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return t.timestamp()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("log")
    ap.add_argument("--time-col", default="unix_time")
    ap.add_argument("--offset-s", type=float, default=0.0)
    a = ap.parse_args()
    rows = []
    with open(a.log, newline="") as f:
        for r in csv.DictReader(f):
            t = parse_t(r[a.time_col]) + a.offset_s
            vals = {}
            for k, v in r.items():
                if k == a.time_col:
                    continue
                try:
                    vals[k] = float(v)
                except (TypeError, ValueError):
                    pass
            rows.append((t, vals))
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise SystemExit("empty log")
    t_lo, t_hi = rows[0][0], rows[-1][0]
    n_runs = 0
    for sj in sorted(glob.glob(os.path.join(RESULTS, "**", "summary.json"), recursive=True)):
        d = os.path.dirname(sj)
        out = {}
        for lvl in json.load(open(sj, encoding="utf-8")):
            t0, t1 = lvl.get("measure_start_unix"), lvl.get("measure_end_unix")
            if t0 is None or t1 is None or t1 < t_lo or t0 > t_hi:
                continue
            sel = [v for t, v in rows if t0 <= t <= t1]
            if not sel:
                continue
            agg = {"rows": len(sel)}
            for k in sel[0]:
                xs = [s[k] for s in sel if k in s]
                agg[f"{k}_mean"] = round(sum(xs) / len(xs), 3)
                agg[f"{k}_max"] = round(max(xs), 3)
            out[f"{lvl.get('codec')}/{lvl.get('n_streams')}"] = agg
        if out:
            with open(os.path.join(d, f"external_{a.name}.json"), "w", encoding="utf-8") as f:
                json.dump(out, f, indent=2)
            n_runs += 1
    print(f"{a.name}: attached to {n_runs} run dirs")


if __name__ == "__main__":
    main()
