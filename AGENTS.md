# Brief for a coding agent: reproduce the measurements

You are asked to measure again how many cameras each of four edge AI boards holds, with this repository, and to
report how your numbers compare with the original study. You work on real hardware in a lab LAN, over SSH.

## Read first

1. [README.md](README.md): what is measured and the expected table.
2. [docs/METHOD.md](docs/METHOD.md): the criterion and how a limit is found.
3. [docs/REPRODUCE.md](docs/REPRODUCE.md): the steps you will follow.
4. [docs/BOTTLENECKS.md](docs/BOTTLENECKS.md): what each board needed. Most surprises are described there.
5. `LAB_ACCESS.local.md` in the root of your checkout: host addresses, logins and the state the boards were left in.
   It is not in git. If it is missing, ask the user for it. Copy `LAB_ACCESS.example.md` to see the shape.

## Hard rules

- **Never publish lab details.** Addresses, host names, logins and passwords from `LAB_ACCESS.local.md` must not go into
  any tracked file, commit, issue or pull request. Result directories record the sender address and host names,
  so `results/` stays out of git: do not force-add it.
- **Do not change what is measured.** Do not edit the configs, the criterion, `analysis/` or the levels to get closer
  to the expected numbers. If you must change something to make a board work at all, say exactly what in your report.
- **Install into a new directory** on every machine (e.g. `~/repro/edge-ai-multistream-benchmark`). Do not modify,
  move or delete anything outside it, in particular the original installation that `LAB_ACCESS.local.md` lists.
  Installing missing build dependencies with `apt install` is fine. Never upgrade or remove packages, and never
  change the HailoRT, QNN or GStreamer versions. If the board would need that, stop and ask. A plain `apt install`
  also upgrades packages the new one depends on (a `-dev` package once pulled in a systemd update). Simulate first with
  `apt-get -s install <package>`, then install with `apt-get install --no-upgrade <package>`. If the simulation lists
  upgrades or removals, stop and ask.
- **Hailo-10H: power-cycle, do not reboot.** Before each part of its series, ask the user to switch the board off
  and on, unless `LAB_ACCESS.local.md` says how you can do it yourself. The series refuses to start when the NPU is
  slow.
- **Rubik Pi 3: never SIGKILL a pipeline.** A killed pipeline leaks hardware decoder sessions until a reboot.
  `tools/env/rubik.sh` already stops runs with SIGINT, and the series stops when it detects a leak. Then reboot the
  board (`sudo reboot`) and continue with the remaining cells.
- **Over SSH, never use `pkill -f <pattern>`.** The pattern also matches your own SSH command and kills your
  session. Kill by PID.
- **Shared sender.** The sender and its link serve every board. Prefer to measure one board at a time. If you run
  boards in parallel, run `sender/monitor.py` and show that the sender stayed well below its limits.
- **Ask before** stopping services on the sender, rebooting the sender, or anything the owner of a machine
  should know about. `LAB_ACCESS.local.md` lists what needs asking.

## Steps

1. Check the sender (docs/REPRODUCE.md section 1): wired address, 64 streams for each of `h264 h265 h264sub
   h265sub`, and a stream readable from a board.
2. Per board: clone into a new directory, install, build, get the models, run `preflight` and one `--dry-run`. Then
   start the series detached and follow `results/<board>/progress.log`. A series takes about 1.5–2.5 hours.
3. Build the Qualcomm models on the PC (models/README.md) before the Rubik Pi 3 and RB5 Gen2 series. If
   `LAB_ACCESS.local.md` points to ready toolchains or earlier builds, you may use the toolchains. Build the models
   again from this repository rather than copying old `.so` files, and say which you did.
4. When a `LIMIT ... >= N` line says the first level held, measure that cell again with higher levels: source the
   env script and call `tools/find_limit.sh` with the same config, codec and model. For `LIMIT ... = none`, do the
   same with lower levels.
5. Collect every board's `results/` into one checkout and run `python3 analysis/limits.py` and
   `python3 analysis/limits.py --runs`.

## Report

Give the user:

- the table printed by `analysis/limits.py`, your value next to the expected one for all 32 cells;
- for every cell that differs by more than one camera: what failed at the next level (`--runs`), and your best
  explanation with evidence (versions from `env_info.json`, PCIe link, throttling, sender load, decoder errors);
- every deviation from docs/REPRODUCE.md, every workaround, and anything you could not do;
- the software versions per board, from `env_info.json` or `preflight`.

Do not round, average or drop runs. A level counts only when it passed 3 of 3 repetitions.
