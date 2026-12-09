# Reproducing the measurements

This page takes you from bare boards to the results table. Read [METHOD.md](METHOD.md) first for what is
measured, and keep [BOTTLENECKS.md](BOTTLENECKS.md) at hand: most surprises are described there.
[AGENTS.md](../AGENTS.md) adds the rules for a coding agent that runs all of this for you.

Contents: [What you need](#what-you-need) · [1. Sender](#1-sender) · [2. Every board](#2-every-board) ·
[Raspberry Pi 5 + Hailo-8L](#raspberry-pi-5--hailo-8l) · [Raspberry Pi 5 + Hailo-10H](#raspberry-pi-5--hailo-10h) ·
[Rubik Pi 3](#rubik-pi-3) · [RB5 Gen2](#rb5-gen2) · [3. Analysis](#3-analysis) · [What counts as reproduced](#what-counts-as-reproduced)

## What you need

- The four boards from the [README](../README.md), each with its accelerator and a wired Ethernet link.
- A separate Linux PC as the RTSP **sender**, wired to the same switch. It is not under test, but it must keep up:
  in the study it served 64 streams per codec and stream size (256 `ffmpeg -c copy` processes).
- An x86-64 Linux machine (WSL works) to build the Qualcomm models, see [models/README.md](../models/README.md).
- Time: one run takes 1–2 minutes and a cell takes 5–9 runs, so one board takes about 1.5–2.5 hours.

All boards in the study sat in one LAN with the sender. The paths below are relative to a checkout of this
repository on each machine. Install into a new directory and leave anything else on the board alone.

## 1. Sender

Needs Python 3, `ffmpeg` with libx264 and libx265, and a [MediaMTX](https://github.com/bluenviron/mediamtx/releases)
binary in `sender/tools/mediamtx` (any 1.x release).

```bash
cd sender && mkdir -p media tools
curl -fLo media/rush_hour_1080p25.y4m       https://media.xiph.org/video/derf/y4m/rush_hour_1080p25.y4m
curl -fLo media/pedestrian_area_1080p25.y4m https://media.xiph.org/video/derf/y4m/pedestrian_area_1080p25.y4m
python3 sender.py prepare media/rush_hour_1080p25.y4m media/pedestrian_area_1080p25.y4m   # 1080p, H.264 + H.265
python3 sender.py prepare-sub                                                               # 640x360 sub-stream
nohup python3 sender.py serve --streams 64 --codecs h264,h265,h264sub,h265sub > serve.log 2>&1 &
```

`prepare` joins the two clips, converts them to a constant 15 FPS and encodes them with a 1 s closed GOP and no
B-frames (1080p at 4 Mbit/s, 640×360 at 512 kbit/s). `serve` publishes `rtsp://<sender>:8554/<codec>/s<k>`, each
stream the file looped without re-encoding. Open TCP 8554 in the sender's firewall.

Check before every series:

- the sender answers on its **wired** address. A second interface in the same subnet (Wi-Fi) with a better route
  metric makes it reply over Wi-Fi, and streams drop to 2–10 FPS;
- from a board, `gst-discoverer-1.0 rtsp://<sender>:8554/h264/s0` shows 1920×1080 at 15/1, and `.../h264sub/s0`
  shows 640×360. `gst-discoverer-1.0` comes with `gstreamer1.0-plugins-base-apps`, which the boards do not have by
  default. Without it, the caps of the stream show the same:
  `timeout -s INT 8 gst-launch-1.0 -v rtspsrc location=rtsp://<sender>:8554/h264/s63 latency=50 protocols=tcp ! rtph264depay ! h264parse ! fakesink 2>&1 | grep -oE 'width=\(int\)[0-9]+, height=\(int\)[0-9]+|framerate=\(fraction\)[0-9]+/[0-9]+' | sort -u`
  (use `rtph265depay ! h265parse` for H.265, and check the last stream, `s63`, too);
- optionally run `python3 sender/monitor.py --out sender_monitor.csv` on the sender during a series, to show that it
  was not the bottleneck.

Every board reads the sender address from `EB_SENDER_HOST`:

```bash
export EB_SENDER_HOST=<wired address of the sender>
```

## 2. Every board

Install the Python side of the harness and check a config:

```bash
sudo apt install python3-gi gir1.2-gstreamer-1.0 python3-yaml python3-numpy gstreamer1.0-tools \
                 build-essential pkg-config nlohmann-json3-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev
. tools/env/<board>.sh                               # sets EB_* paths and the run settings of this board
python3 -m gbench preflight --config configs/<config>.yaml       # elements found, versions, model files
python3 -m gbench run --config configs/<config>.yaml --mode zone-alarm --codec h264 --streams 2 --dry-run
```

`--dry-run` prints the GStreamer pipeline without running it. Configs refer to paths as `${EB_ROOT}`,
`${EB_BUILD}` and `${EB_MODELS}`. The env scripts set them to the checkout, `build/` and `models/out/`. One cell is
measured with:

```bash
tools/find_limit.sh configs/<config>.yaml <codec> <model file> <levels, high to low>
```

Each series script in `tools/series/` runs the eight cells of its board this way, with levels that start two
above the original limits. An optional `grep -E` pattern selects cells, e.g. `tools/series/rubik.sh 'h265'`.
Results go to `results/<board>/`. `progress.log` there has one line per run and a `LIMIT` line per cell. Run a
series detached (`nohup ... &` or `setsid`), because it outlives an SSH session.

`find_limit.sh` starts at the highest level given. Each level gets up to three repetitions, and the first
failing repetition moves one level down. The first level that passes three times is the limit, and the failing
level above it is recorded too. If the first level given already holds, the script says the limit may be higher.

### Raspberry Pi 5 + Hailo-8L

Raspberry Pi OS Trixie (64-bit). In the study: kernel 6.18, GStreamer 1.26.2, HailoRT 4.23.0, TAPPAS core 5.1.

```bash
sudo apt install hailo-all gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav
# /boot/firmware/config.txt: dtparam=pciex1_gen=3, and the fan at full speed through the fan_temp* parameters
# (e.g. dtparam=fan_temp0=20000,fan_temp0_speed=255); reboot
hailortcli fw-control identify            # HAILO8L, firmware 4.23
models/fetch_hailo.sh                     # HEFs into models/out/
tools/build/rpi.sh 8l                     # zonealarm, YOLO26n post-process
. tools/env/rpi8l.sh && nohup tools/series/rpi8l.sh > results/rpi8l_series.log 2>&1 &
```

Use the official 27 W power supply. The analysis drops runs with under-voltage or throttling. Our M.2 HAT had a
PCIe switch that limits the link to Gen2 x1. Check `sudo lspci -vv | grep LnkSta` and see
[BOTTLENECKS.md](BOTTLENECKS.md#hailo-8l). A different HAT changes the YOLO26n cells.

### Raspberry Pi 5 + Hailo-10H

Raspberry Pi OS Trixie Lite, Raspberry Pi AI HAT+ 2. In the study: kernel 6.18, GStreamer 1.26.2, HailoRT and
firmware 5.5.0, TAPPAS core 5.1.0.

```bash
sudo apt install hailo-h10-all gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav git cmake
# Replace the HailoRT from the Raspberry Pi repository (5.1.1 was unstable with the Model Zoo v5.5.0 HEFs) with
# HailoRT 5.5.0 for arm64 and its PCIe driver package from Hailo, then hold them:
sudo apt install ./hailort_5.5.0_arm64.deb ./hailort-pcie-driver_5.5.0_all.deb && sudo apt-mark hold <those packages>
# config.txt: dtparam=pciex1_gen=3, fan at full speed; then POWER-CYCLE the board
hailortcli fw-control identify            # HAILO10H, firmware 5.5.0
models/fetch_hailo.sh
tools/build/rpi.sh 10h                    # + nhcwpack and the patched hailonet in build/gstnhcw
. tools/env/rpi10h.sh
nohup tools/series/rpi10h.sh y26 > results/rpi10h_y26.log 2>&1 &     # power-cycle, then:
nohup tools/series/rpi10h.sh v6  > results/rpi10h_v6.log  2>&1 &
```

**Power-cycle the board before each part.** A reboot does not reset the module. HailoRT 5.5.0 keeps module
memory after every pipeline start and stop, and YOLO26n slows down as it fills. Each part checks the model with
`hailortcli benchmark` before and after (`results/rpi5-hailo10h/npu_check.log`). The YOLO26n part refuses to start
below 180 FPS and the YOLOv6n part below 235 FPS (the study measured 188 and 245). It also refuses when it cannot read
the FPS from the benchmark output. If it refuses, power-cycle the board again and retry. Read the numbers in
`npu_check.log` after each part too: the "after" check only warns. The YOLOv6n 640×360 cells use the NHCW element and the patched `hailonet`
([BOTTLENECKS.md](BOTTLENECKS.md#hailo-10h)). `tools/env/rpi10h.sh` loads them from `build/gstnhcw` without
touching the system plugin directory.

### Rubik Pi 3

Ubuntu 24.04 for the Rubik Pi 3, with Qualcomm's GStreamer plugins (`qtimlqnn`, `qtimlvconverter`,
`v4l2h264dec`/`v4l2h265dec`) and the QNN runtime from Qualcomm's Ubuntu repository. In the study: kernel
6.8.0-1090-qcom, GStreamer 1.24.2, QAIRT 2.49 (`/usr/lib/libQnnHtp.so`).

```bash
gst-inspect-1.0 qtimlqnn | grep -m1 Version
sudo apt install gstreamer1.0-libav       # software decoding of the streams above the hardware decoder's limit
# copy the models built on the PC (models/README.md) to models/out/: libyolo26np_v68_perf.so, libyolov6np_v68_perf.so
# QNN headers for the build: include/QNN of the QAIRT SDK, copied to the board
EB_QNN_INCLUDE=<dir>/QNN tools/build/qcom.sh rubik        # zonealarm, qnnquiet
. tools/env/rubik.sh && nohup tools/series/rubik.sh > results/rubik_series.log 2>&1 &
```

The series forces the fan to full speed. After every run it checks that no hardware decoder session was left
open. If one was, it stops: reboot the board and run the remaining cells (pattern argument). Never stop a
pipeline with SIGKILL on this board. `tools/env/rubik.sh` sets the timeout signal to SIGINT.

### RB5 Gen2

The Ubuntu 22.04 image of the RB5 Gen2 (Qualcomm QCS8550), as root, with its own Weston running (the `gles`
converter needs it). In the study: kernel 5.15, GStreamer 1.20.3. The image has no `qtimlqnn` and an old QNN 2.31.
Both come from elsewhere:

```bash
# QNN 2.51 runtime from the QAIRT 2.51 SDK, into a directory of your own (EB_QNN_ROOT):
#   lib/     <- <SDK>/lib/aarch64-oe-linux-gcc11.2/*
#   skel/    <- <SDK>/lib/hexagon-v73/unsigned/*
#   include/ <- <SDK>/include/QNN  (as include/QNN)
export EB_QNN_ROOT=<that directory>
tools/build/qcom.sh rb5                   # zonealarm, qnnquiet, qtimlqnn from the IM SDK sources -> build/qtimlqnn
# models from the PC to models/out/: libyolo26np_perf.so, libyolov6np_perf.so
. tools/env/rb5.sh && nohup tools/series/rb5.sh > results/rb5_series.log 2>&1 &
```

After a reboot Weston may not be running (it was not on our board). Check for the socket and start Weston before the
series if it is missing (`tools/env/rb5.sh` only prints a warning when it is not there):

```bash
systemd-run --unit=eb-weston --setenv=XDG_RUNTIME_DIR=/run/user/0 --collect weston --backend=sdm-backend.so --socket=wayland-1
ls /run/user/0/wayland-1        # the socket must exist
# afterwards: systemctl stop eb-weston
```

This is a transient unit: it is gone after a reboot, so repeat it then. The image's `/etc/xdg/weston/weston.ini` is used.

The series pins interrupts off the little cores (`tools/rb5_irq_pin.sh`, stops `msmirqbalance` until reboot). It
runs gbench under `taskset -c 3-7` and opens decoders 0.5 s apart. The last two cells run two gbench
processes at once (`EB_PROCS=2`) and need at least 30 sender streams per codec. If `pip` packages are missing on
the image, install them with `pip install --target build/pylib pyyaml numpy`. The env script adds that directory to
`PYTHONPATH`.

## 3. Analysis

Copy `results/` of every board into one checkout (e.g. `rsync -a board:<checkout>/results/ results/`), then:

```bash
python3 analysis/limits.py                # table: cameras held vs the original study, reason at the next level
python3 analysis/limits.py --runs         # every run: FPS of the slowest camera, p95, CPU, pass/fail and why
python3 analysis/limits.py --figures      # analysis/figures/out/cameras_{h264,h265}.svg (needs matplotlib)
```

`limits.py` applies the criterion to every `summary.json` it finds. It does not trust the PASS/FAIL lines of the
series, so you can also feed it runs you made by hand.

## What counts as reproduced

The expected values are in [analysis/expected_results.json](../analysis/expected_results.json). Treat a difference
of one camera as noise: a level right at the limit can pass 2 of 3 repetitions in one series and 3 of 3 in the
next. For any larger difference, look at the `limited_by` field of the cell
and the `--runs` output, and check the matching section of [BOTTLENECKS.md](BOTTLENECKS.md). The most likely
causes are a different PCIe link, a missing setting from this page, the Hailo-10H not power-cycled, a sender on
Wi-Fi, or other software versions. `env_info.json` in every run records the versions.
