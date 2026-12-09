# Results (not in git)

The series scripts write here, one directory per board:

```
results/<board>/
  progress.log                       one line per run (PASS/FAIL and why), one LIMIT line per cell
  logs/                              gbench output of every run (on Qualcomm also the qtimlqnn error lines)
  <platform>_zone-alarm_<time>-<id>/  one run: env_info.json (config, versions, hardware), summary.json (the record the
                                     criterion is applied to), summary.csv, samples.csv (CPU, memory, temperatures, clocks)
  _parts/p1, _parts/p2               RB5 Gen2 two-process runs: each process; the combined run sits next to the others
```

`python3 analysis/limits.py` reads every `summary.json` below this directory. Everything here except this file is
ignored by git, because run directories record lab details (the sender address, host names). Publish tables made
from them, not the directories.
