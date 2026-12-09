# How many cameras can one edge AI board analyse?

This repository holds the method, code and results behind the article
**"TOPS is not everything: what to consider in your edge AI solution"**
<!-- ARTICLE_URL: put the link to the published article here -->.
We counted how many 15 FPS camera streams four edge boards can carry through the whole pipeline: receive the
RTSP stream, decode it, prepare the frame, run a person detector on the NPU and raise a restricted-zone
alarm. The detector is YOLO26n or YOLOv6n.

![One edge device, many cameras: restricted-zone alarm](docs/img/scenario.svg)

| | Raspberry Pi 5 + Hailo-8L | Raspberry Pi 5 + Hailo-10H | Rubik Pi 3 | RB5 Gen2 |
|---|---|---|---|---|
| CPU | 4× Cortex-A76 2.4 GHz | 4× Cortex-A76 2.4 GHz | QCS6490: 4× A78 + 4× A55 | QCS8550: 1× X3 + 4× A715/A710 + 3× A510 |
| AI accelerator | Hailo-8L, 13 TOPS INT8 | Hailo-10H, 20 TOPS INT8, 8 GB on-module RAM | Hexagon HTP (v68), 12 TOPS | Hexagon HTP (v73), 48 TOPS |
| Hardware video decoder | H.265 only | H.265 only | H.264 and H.265 | H.264 and H.265 |
| Accelerator link | PCIe Gen2 x1 (M.2 HAT with a PCIe switch) | PCIe Gen3 x1 (AI HAT+ 2) | in the SoC | in the SoC |

## The criterion

A board **"holds N cameras"** when, with N cameras running at the same time, it meets all of these:

1. **Every camera is analysed smoothly.** Even the slowest camera gets at least 95% of 15 FPS, i.e. 14.25
   analysed frames per second.
2. **The alarm is not late.** 95% of frames pass the whole pipeline in under 250 ms (p95 ≤ 250 ms).
3. **The output is valid.** Every frame goes through the model without an error, and detections and alarms are
   actually produced. Every exported frame is read by the alarm step, the alarm fires on the reference clip, and on
   Qualcomm boards no NPU execution is rejected.
4. **It is not a fluke.** The conditions hold in 3 out of 3 repetitions.

The worst camera counts, not the sum or the average: a single starved camera leaves its zone unguarded even when
the average looks fine. Every level is a 30 s measurement window after a warm-up. The details are in
[docs/METHOD.md](docs/METHOD.md).

## Results

Cameras held within the criteria. Each camera sends 15 FPS: either its main 1080p stream or its 640×360
sub-stream (most IP cameras send both). Both models take a 640×640 input, so the frame is letterboxed: 1080p is
first scaled down to 640×360, then black bars are added above and below.

**H.264**

| Board | YOLO26n 1080p | YOLO26n 640×360 | YOLOv6n 1080p | YOLOv6n 640×360 |
|---|---|---|---|---|
| RPi 5 + Hailo-8L | 4 † (PCIe link) | 4 † (PCIe link) | 9 (CPU) | 18 (NPU) |
| RPi 5 + Hailo-10H | 9 (CPU) | 12 (NPU) | 9 (CPU) | 22 * (CPU) |
| Rubik Pi 3 | 15 (CPU) | 19 (NPU) | 16 (CPU) | 20 (NPU) |
| RB5 Gen2 | 33 (CPU) | 36 (NPU) | 33 (CPU) | 58 ‡ (NPU) |

**H.265**

| Board | YOLO26n 1080p | YOLO26n 640×360 | YOLOv6n 1080p | YOLOv6n 640×360 |
|---|---|---|---|---|
| RPi 5 + Hailo-8L | 4 † (PCIe link) | 4 † (PCIe link) | 13 (CPU) | 18 (NPU) |
| RPi 5 + Hailo-10H | 12 (NPU) | 12 (NPU) | 14 (CPU) | 26 * (CPU) |
| Rubik Pi 3 | 13 (CPU) | 18 (NPU) | 13 (CPU) | 19 (NPU) |
| RB5 Gen2 | 33 (CPU) | 36 (NPU) | 33 (CPU) | 56 ‡ (NPU) |

In brackets: what limited the board at the next level. **CPU** means video handling (decoding, and on the
Raspberry Pi also converting and scaling the frame). On Qualcomm boards it means the streams that no longer fit
in the hardware decoder were decoded in software. **NPU** means inference. **PCIe link** means moving data
between the CPU and the accelerator.

- † One shared inference element with a batch across cameras. With one element per camera (batch 1) it is 3.
- \* Our input repacking on the CPU (NHWC → NHCW) and one shared inference element. With the vendor elements
  only it is 15 (H.264).
- ‡ Two processes. One process tops out at 53 NPU sessions on this board.
- All Qualcomm cells use the vendor inference element with the QNN logger set to ERROR
  ([tools/qnnquiet](tools/qnnquiet)). The stock element asks for VERBOSE logging, which costs 16–38% of NPU
  throughput.

![Cameras held, H.264](docs/img/fig1_cameras_h264.svg)
![Cameras held, H.265](docs/img/fig2_cameras_h265.svg)

### What crossing the limit looks like (H.264, 640×360, YOLOv6n)

On the Rubik Pi 3 and the Hailo-8L the NPU cannot keep up, while the CPU stays below 80%. On the Hailo-10H the
Raspberry Pi CPU cannot keep up (over 90%). On the RB5 Gen2 latency and FPS stay within the limits. What fails
there is inference: with too many executions waiting, the NPU rejects some of them. The GStreamer element logs
an error and passes the frame on without results, so FPS and latency look fine while some frames are never
analysed.

![p95 latency vs number of streams](docs/img/fig3_latency.svg)
![Slowest-stream FPS vs number of streams](docs/img/fig4_fps.svg)

### Vendor tools, without GStreamer

The same models run alone with the vendor benchmark tools. Single-stream inference throughput, batch 1 unless
stated otherwise:

| Board | Tool | YOLO26n | YOLOv6n |
|---|---|---|---|
| RPi 5 + Hailo-8L | `hailortcli` (HailoRT 4.23.0) | 46 FPS (batch 8: 69) | 284 FPS |
| RPi 5 + Hailo-10H | `hailortcli benchmark` (HailoRT 5.5.0) | 188 FPS | 245 FPS |
| Rubik Pi 3 | `qnn-throughput-net-run` (QAIRT 2.49) | 287 inf/s | 296 inf/s |
| RB5 Gen2 | `qnn-throughput-net-run` (QAIRT 2.51) | ~570 inf/s | ~1050 inf/s |

The Hailo Model Zoo lists higher numbers for the Hailo-8L and the Hailo-10H. Its measurements use a PC with
PCIe Gen3 x4. Why our numbers are lower is explained in [docs/BOTTLENECKS.md](docs/BOTTLENECKS.md).

## What we learned

- **At 1080p the NPU is rarely the limit.** The CPU is: decoding, plus preparing the frame for the model.
  The RB5 Gen2 does best because it has the most hardware decoder sessions (32).
- **The model matters more than TOPS.** YOLO26n does not fit in one Hailo-8L context. Its weights and the
  intermediate data of its 4 contexts cross the Gen2 x1 link for every frame, so the link sets the limit.
- **The hardware H.265 decoder helps the Raspberry Pi, at 1080p in particular.** It only helps once GStreamer
  converts the decoder's tiled output format cheaply ([docs/BOTTLENECKS.md](docs/BOTTLENECKS.md#raspberry-pi-5)).
- **The Rubik Pi 3 runs YOLO26n better than the Hailo-10H**, despite its lower datasheet TOPS. The vendor tools
  confirm it.
- **Defaults of vendor elements, the scheduler, interrupts and per-process limits** moved the results by tens
  of percent. All of them are described, with the fix we used, in [docs/BOTTLENECKS.md](docs/BOTTLENECKS.md).

## Repository layout

```
gbench/            the harness: builds the GStreamer pipeline for N cameras, measures FPS / latency / CPU per level
configs/           one YAML per board and variant: the final configurations behind the tables
sender/            RTSP sender: prepares the clips and serves N looped streams per codec (MediaMTX + ffmpeg -c copy)
tools/             our components: zonealarm (C++ alarm step), qnnquiet (QNN log level), gstnhcw (NHCW repack
                   element + hailonet patch), hailo_post (YOLO26n post-process for hailofilter)
tools/find_limit.sh, tools/verdict.py      one cell: descending levels, 3 repetitions, pass/fail
tools/env/, tools/series/, tools/build/    per-board settings, the eight cells of each board, build scripts
models/            how to download or build every model (no model files in the repository)
analysis/          recomputes the limits from result files, compares them with the study, draws figures
docs/              method, reproduction steps, bottlenecks and how we handled them
```

## Reproducing

[docs/REPRODUCE.md](docs/REPRODUCE.md) goes step by step: sender, each board, models, series and analysis.
[AGENTS.md](AGENTS.md) is a short brief for a coding agent that runs the reproduction for you. Expected
results in machine-readable form: [analysis/expected_results.json](analysis/expected_results.json).

The repository holds no model files, SDK files, video clips or raw measurement logs. The model weights and
clips come with their own licences (YOLOv6: GPL-3.0; Ultralytics YOLO26: AGPL-3.0; Hailo Model Zoo: see its
repository; test clips: Xiph.org test media). Check them before you redistribute anything you build.

## Licence

Apache License 2.0, see [LICENSE](LICENSE). The licence covers the code and documentation in this repository,
not the third-party models, SDKs or clips they use.
