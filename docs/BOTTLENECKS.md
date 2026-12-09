# Bottlenecks we hit and how we handled them

Each board hit several limits before the one in the results table. Some were real hardware limits. Others came
from defaults, drivers or the way the vendor elements are used, and a setting or a small component of ours
removed them. This page lists both kinds, per board, with the numbers. Everything here is part of the final
method unless it says otherwise.

Contents: [Raspberry Pi 5](#raspberry-pi-5) · [Hailo-8L](#hailo-8l) · [Hailo-10H](#hailo-10h) ·
[Rubik Pi 3](#rubik-pi-3-qcs6490) · [RB5 Gen2](#rb5-gen2-qcs8550) · [Both Qualcomm boards](#both-qualcomm-boards) ·
[General](#general)

## Raspberry Pi 5

**H.264 is decoded in software.** The Raspberry Pi 5 has a hardware decoder for H.265 only. With H.264 at
1080p the four Cortex-A76 cores run out at 9 cameras with either accelerator.

**The hardware H.265 decoder needs a cheap conversion.** `v4l2slh265dec` outputs `NV12_128C8`, a tiled format
(SAND128). GStreamer's generic converter unpacks it slowly: about 20 ms of CPU per 1080p frame with default
settings, more than decoding H.264 in software. One `videoconvertscale` pass with three options brings it to
about 4.6 ms. Both the method and the chroma options are needed: either one alone does not help.

```
v4l2slh265dec ! videoconvertscale add-borders=true method=nearest-neighbour chroma-mode=none dither=none
              ! video/x-raw,format=RGB,width=640,height=640,pixel-aspect-ratio=1/1
```

CPU time for 300 frames of 1080p (one pipeline): hardware decode + fast conversion 2.3 s; H.264 software path
3.3 s; H.265 software path 5.1 s; hardware decode + default conversion 7.1 s. Against the software path with
bilinear scaling, the detections on the test clip agree with recall 0.961 and precision 0.951. The two default
paths differ from each other by the same amount. With this conversion H.265 holds more cameras than H.264 at
1080p (13 and 14 against 9). It also holds more on the Hailo-10H at 640×360 (26 against 22). The configs are
`configs/*_hwfast.yaml`.

> Trap: `glupload ! glcolorconvert ! gldownload` after the hardware decoder returns **solid green frames**
> (the texture is never filled), while FPS and CPU look excellent. Always look at decoded frames, not only at the
> numbers.

**Interrupts do not matter here.** Interrupts from the accelerator and the network (2–3 thousand per second) all
land on core 0. At 18 cameras core 0 is at 77% and the other cores at 73%, so pinning is not needed.

**Power supply.** Runs with under-voltage (now or since boot) or active throttling in the measurement window
are discarded by the analysis. The Hailo-10H Pi needs the official 27 W supply.

## Hailo-8L

**The PCIe link limits YOLO26n.** The Hailo-8L sits on a third-party M.2 HAT whose PCIe switch only supports
Gen2 x1, whatever `dtparam=pciex1_gen=3` says. The Hailo-8L has no memory of its own. YOLO26n compiles to 4
contexts on it, so for every frame the weights and the intermediate data of each context cross the link.
`hailortcli` gives 46 FPS at batch 1 and 69 at batch 8, against 111 / 255 in the Hailo Model Zoo, measured with
PCIe Gen3 x4. Lowering the link to Gen1 halves the throughput of both models (YOLO26n 45.7 → 23.8 FPS,
YOLOv6n 283 → 137), so the link sets the pace. For comparison, a Hailo-8 in a PC on PCIe Gen3 x4 matched the
Model Zoo (159 FPS against 154). The Hailo-8 is a bigger chip and runs YOLO26n in 3 contexts, so this does not
separate the chip from the link.

**Cross-camera batching gives one more camera.** With one `hailonet` per camera (batch 1), 3 cameras pass.
One shared `hailonet` with a batch equal to the number of cameras reloads the contexts once per batch instead
of once per frame, and 4 cameras pass in every cell. 5 do not (12.4–12.8 FPS). The topology is
`hailoroundrobin` → one `hailonet` → `hailostreamrouter`, in `configs/rpi5_hailo_trixie_batch*.yaml`. The
round-robin mode matters. The default blocking mode raises p95 to 130–162 ms at 4 cameras, and it stops every
camera when one stops sending. Funnel and non-blocking modes have neither problem (`GB_VARS=rr_mode=0` in the
series script). Batching helps only a multi-context model on a narrow link.

**YOLOv6n fits in one context.** It reaches 283 FPS on the same board, and 18 cameras at 640×360 are the NPU
limit (18 × 15 = 270 FPS).

## Hailo-10H

**The 8 GB of on-module RAM does not remove context switching.** YOLO26n still compiles to 4 contexts on the
Hailo-10H. The weights stay in the module's memory, so nothing crosses PCIe (the profiler shows zero DDR
bandwidth over the link), but the chip still switches between contexts. In the runtime profile inference takes
37% of the time, draining between contexts 44% and sequencer setup 10%. `hailortcli benchmark` gives 188 FPS,
so 12 cameras is the NPU limit (13 × 15 = 195).

**It does not reach the Model Zoo numbers, and the link is not the reason.** The Model Zoo lists 234 FPS
(YOLO26n) and 506 FPS (YOLOv6n), measured on a PC with PCIe Gen3 x4. Lowering the Raspberry Pi link from Gen3
to Gen2 does not change our numbers (YOLO26n 188.7, YOLOv6n 245.8). Only Gen1 lowers them, to 133.5 and
148.8. The Pi CPU is almost idle during the test and the power mode makes no difference. The YOLOv6n gap is
explained below. For YOLO26n the gap lies in the module, its firmware or HailoRT 5.5.0 (or in how the Model Zoo
measures).

**YOLOv6n is limited by input reordering on the module.** The application and GStreamer deliver images in
NHWC order. The chip wants NHCW, and the module's own CPU reorders every frame. That caps YOLOv6n at about
245 FPS, below the Hailo-8L's 283. The same HEF fed with NHCW input gives 465 FPS. Our fix
([tools/gstnhcw](../tools/gstnhcw)) has two parts:

- a small GStreamer element `nhcwpack` repacks the frame on the Pi CPU (about 0.15 ms per 640×640 frame);
- `hailonet no-transform=true` then passes it through. The stock `hailonet` from HailoRT 5.5.0 refuses
  `no-transform` for HEFs with NMS (`HAILO_NOT_FOUND`), so we apply a 3-line patch and load the patched plugin
  from a separate directory.

Frame by frame, the detections of the NHCW path match the normal path exactly (299 frames).

**At most 16 `hailonet` instances.** The HailoRT server on the module accepts at most 16 at a time. The 17th
gets `HAILO_DEVICE_TEMPORARILY_UNAVAILABLE`. Above 16 cameras we use one shared `hailonet`: `hailoroundrobin`
(funnel) → `nhcwpack` → `hailonet` → `hailofilter` → `hailostreamrouter`
(`configs/rpi5_hailo10h_trixie_nhcw_rr*.yaml`). With it YOLOv6n at 640×360 holds 22 cameras on H.264 and 26 on
H.265, instead of 15. The Pi CPU becomes the limit (91–96%).

**Batching does not work on HailoRT 5.5.0.** `hailortcli run2 -m full_async` with the Model Zoo v5.5.0 HEF
fails at batch 2, 4 and 8 ("Waiting for async pipeline to be ready has timed out"). In the pipeline a batched
`hailonet` gave the same total throughput as batch 1. The YOLO26n row therefore uses batch 1 per camera.

**Each pipeline start leaks module memory.** With HailoRT 5.5.0 every pipeline start and stop left part of the
module's memory in use. Within an hour of tests YOLO26n throughput fell from 188 to 91 FPS without any error.
A Pi reboot does not reset the AI HAT+ 2: only a power cycle does. Measure right after a power cycle, and check
`hailortcli benchmark` before and after a series.

## Rubik Pi 3 (QCS6490)

**The hardware decoder has two limits.** The `msm_vidc` driver allows 16 sessions, one per stream, so 16
streams at 640×360. At 1080p the decoder runs out of memory at the 10th stream, so 9 streams fit. The hybrid
configs decode the first 9 (1080p) or 16 (640×360) streams in hardware and the rest in software
(`avdec_h264` / `avdec_h265`). The software streams are what limit 1080p. Read `dmesg` at the first error: the
driver says which limit it hit.

> Trap: a hardware decoder process killed with `kill` leaks its `msm_vidc` sessions. The decoder then refuses
> new streams until a reboot. Let the harness stop pipelines itself, and reboot if you had to kill one.

**The vendor detection post-process costs a camera or two.** Qualcomm's `qtimlvdetection` +
`qtimlmetaparser` take about 11 ms of CPU per frame (8 cameras: 23% CPU without it, 39% with it). In the final
method the models emit raw "person only" outputs: boxes [1,8400,4] and a person score [1,8400]. Our C++ step
([tools/zonealarm](../tools/zonealarm), `--raw-yolo`) thresholds them, runs NMS and checks the zone in about
0.04 ms per frame. This took 1080p H.264 from 14 to 16 cameras (YOLOv6n) and from 14 to 15 (YOLO26n). At
640×360 the NPU is the limit, and the C++ step comes out a hair slower there (19 instead of 20 cameras with
YOLOv6n on H.265). The cause is most likely the float output of the person-only model; we did not split it
further.

**Do not pin the pipeline to cores.** The EAS scheduler already uses all cores, and `taskset` made results
worse (unlike the RB5).

**Check the fan.** During one series the kernel switched the fan off by itself. Those runs were discarded.

## RB5 Gen2 (QCS8550)

**Pin interrupts.** The `msmirqbalance` service kept the decoder, NPU and network interrupts on the three
smallest cores, and restored them after manual changes. With the service stopped and our pinning
([tools/rb5_irq_pin.sh](../tools/rb5_irq_pin.sh)), YOLOv6n H.265 at 1080p went from 27 to 31 cameras, and
further with the next fixes.

**Move the pipeline off the little cores.** The WALT scheduler packed the pipeline threads onto the three
efficiency cores (0–2, capacity 280/1024, at 90–99%) while the biggest core sat at about 8%. Running the
pipeline under `taskset -c 3-7` changed three things:

- p95 at 36 cameras (640×360) fell from 112 to 13 ms;
- the YOLOv6n limit at 640×360 rose from 35 to 41 cameras;
- the 1080p limit rose from 30–31 to 33 cameras.

**Start the decoders one at a time.** Opening 28 H.265 decoder sessions at once failed in the driver (5 of
5 tries). Opening them 0.5 s apart (`GB_STAGGER_MS=500`) fixed it. The hard limit is 32 sessions. Streams above
32 are decoded in software and converted by another engine (`fcv`). The 33rd stream at 1080p passed in every
repetition. From the 34th, the software-decoded streams sometimes did not start or stalled, hence 33.

**The `gles` converter needs Weston.** `qtimlvconverter engine=gles` segfaults without a running Wayland
compositor. Use the image's own Weston, started at boot.

**53 NPU sessions per process.** With 54 or more loaded QNN graphs in one process under load, one execution is
sent to the DSP and never returns. The FastRPC trace shows the request without a response, and no error on the
host. Loaded graphs count, not active ones: 54 loaded with 10 running hangs, 53 running works. The model and our
settings do not change the threshold. A second process using the NPU removes the hang, and 2 × 54 or 3 × 40
graphs work. The same QNN 2.51 libraries on another board with a v73 NPU (QCS9075) handle 54–96 graphs in one
process, so the limit is in the RB5 Gen2 platform software on the DSP side. The final 640×360 YOLOv6n series
runs two gbench processes in parallel, each with half the cameras and 16 hardware decoder sessions
(`configs/rb5gen2_qnn_alarm_hybrid_quiet_2p.yaml`, `EB_PROCS=2` in `tools/find_limit.sh`). A level passes when
the two processes pass together: `tools/verdict.py combine` merges them into one run with the slowest stream of
both, the larger p95 and the sum of errors. One process gives 53 cameras.

**The NPU silently rejects work when it is full.** The HTP accepts at most about 28 pending executions,
counted across the whole board. Further ones are rejected within about 1 ms with QNN error 1003 ("Dma
execution failed on the skel side"). `qtimlqnn` logs "Graph execution failed!" and pushes the frame on
**without detections**, so FPS and latency look fine. The harness counts these log lines (`npu_exec_failures`),
and a single rejection fails the run. It happens only when the NPU is saturated, so it does not lower the limits,
but without reading the log a run past the limit looks valid. We only saw the QNN error codes after fixing the
element's log function, which passed a `va_list` to a variadic macro and printed random numbers.

**Thermals.** At 56–58 cameras in two processes the CPU cores reach 90–96 °C. Sampling every 2 s showed the
allowed frequency of all three clusters at the hardware maximum the whole time, and no CPU or cDSP cooling
device engaged (other than the fan).

## Both Qualcomm boards

**The stock inference element asks for VERBOSE logging.** `qtimlqnn` (Qualcomm IM SDK) calls
`logCreate(..., QNN_LOG_LEVEL_VERBOSE)` unconditionally, for every session. In a bare pipeline without decoders
or RTSP this capped the NPU at about 640 (YOLOv6n) and 413 (YOLO26n) inferences per second on the RB5 Gen2. The
vendor tool reached about 1050 and 570 without GStreamer. Changing nothing but the log level to ERROR:

| | YOLOv6n | YOLO26n |
|---|---|---|
| RB5 Gen2 | 637 → 1035 inf/s | 413 → 561 inf/s |
| Rubik Pi 3 | 249 → 301 inf/s | 226 → 271 inf/s |

To do this without rebuilding the element, [tools/qnnquiet](../tools/qnnquiet) is a small shim library
(`libQnnHtpQuiet.so`) passed as `backend=` to `qtimlqnn`. It opens the real `libQnnHtp.so` (path in
`QNN_QUIET_REAL`) and replaces `logCreate` in its function table with one that forces ERROR. On the RB5 Gen2
`QNN_QUIET_REAL` must point to the QNN 2.51 library, not the system's 2.31. Profiling (BASIC) and the burst
power vote made no difference. All Qualcomm cells in the results use it.

A hint that something like this is happening: the vendor tool without GStreamer does clearly more inferences
per second than the whole pipeline, and more than a pipeline without the decoder.

**Model precision depends on the toolchain.** The same YOLO26n converted in one toolchain detected nothing at 8
bits. In another, with a better calibration, it matched the Hailo models. See [models/README.md](../models/README.md).

## General

- `rtspsrc` defaults to a 2000 ms jitter buffer. Set `latency=50`, or you measure two seconds of latency that
  does not exist.
- TAPPAS `hailoexportfile` needs a regular file, not a named pipe, and stopping the pipeline in the wrong order
  can abort the process.
- Watch accelerators during long series. The Hailo-10H slowdown above came without any error.
- The sender must not be a machine under test, and it must use a wired link. A second network interface in the
  same subnet with a lower route metric can make it answer over Wi-Fi (2–10 FPS per stream instead of 15).
