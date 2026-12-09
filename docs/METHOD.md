# Method

## Scenario

One edge device receives N camera streams over the network. For each camera it decodes the video, prepares
the frame for the model, detects people on the NPU and checks whether a person's feet are inside a
restricted zone drawn on that camera's image. When they are, it emits an alarm event. All N cameras run at the
same time, in one device, until the device can no longer keep up.

## Test bench

```
 sender (not under test)                 LAN, wired                    board under test
 MediaMTX + ffmpeg -c copy   ──────── N × RTSP (TCP) ────────►   gbench: one GStreamer branch per camera
 looped reference clip                                            + zonealarm (C++) for the alarm decision
```

- **Sender.** A separate Linux PC serves N looped RTSP streams per codec from a reference clip. It copies the
  streams without re-encoding (`ffmpeg -c copy` into MediaMTX), so it adds almost no load. Each stream exists as
  H.264 and H.265, as a 1080p main stream and a 640×360 sub-stream, all at 15 FPS
  ([sender/](../sender)). It must be on a wired link (see [BOTTLENECKS.md](BOTTLENECKS.md#general)).
- **Clip.** Xiph.org test sequences (pedestrians and street traffic), normalised to a constant 15 FPS with a
  1 s closed GOP and no B-frames. The clip always has people in the zone, so a run with no alarm at all means
  empty detections, not a quiet scene.
- **Board.** Each camera gets its own branch in one GStreamer pipeline:
  `rtspsrc latency=50 protocols=tcp → depay → parse → decoder → queue (leaky) → scale + letterbox 640×640
  → NPU → detection export`. The exceptions are the shared inference element (Hailo, see
  [BOTTLENECKS.md](BOTTLENECKS.md)) and two processes on the RB5 Gen2. Vendor GStreamer elements are used
  wherever they exist: `hailonet` / `hailofilter` / `hailoexportfile` (TAPPAS) on the Raspberry Pi, and
  `qtimlvconverter` / `qtimlqnn` (Qualcomm IM SDK) on the Qualcomm boards.
- **Alarm step.** [tools/zonealarm](../tools/zonealarm) (C++, under 400 lines) reads the detections of every
  camera as they are produced. On Hailo it reads the JSON exported by TAPPAS. On Qualcomm it reads raw "person
  only" network outputs through one FIFO per camera, and thresholds them and runs NMS itself. It checks whether
  the bottom-centre of each person box lies inside the camera's zone polygon, and prints events as JSON lines:
  `enter` when a person enters, `still` every second, `leave` after one second without a person in the zone.
  The zone test costs 0.02–0.3 ms per frame.

## Models

YOLO26n and YOLOv6n with the same weights everywhere, 640×640 input, 8-bit on every board:

- **Hailo:** precompiled HEFs from the Hailo Model Zoo (Hailo-8L and Hailo-10H builds);
- **Qualcomm:** W8A8 QNN models built with QAIRT, with outputs cut to "person only" (boxes [1,8400,4] and a
  person score [1,8400]) for the C++ alarm step. See [models/README.md](../models/README.md).

Agreement with the floating-point model (recall on 24 images outside the calibration set, about ±7 points of
uncertainty):

| | Hailo-8L | Hailo-10H | Rubik Pi 3 |
|---|---|---|---|
| YOLOv6n | 0.92 | 0.92 | 0.82 |
| YOLO26n | 0.78 | 0.83 | 0.82 |

The RB5 Gen2 person-only models were checked on the board, on 300 COCO images outside the calibration set, for
the person class only, against the float model: recall 0.82 (YOLOv6n) and 0.84 (YOLO26n), precision 0.83 and
0.96. That is a different sample (other images, one class), so it does not compare directly with the table.

## What is measured

gbench puts pad probes on the source pads of named elements in every branch and matches frames by their
timestamp (PTS):

| Point | Element | Meaning |
|---|---|---|
| `parse{i}` | parser | compressed frame received: start of the latency |
| `dec{i}` | decoder | frame decoded |
| `pre{i}` | converter | frame in model format |
| `inf{i}` | inference element | NPU result |
| `det{i}` | detection export | end of the latency in zone-alarm mode |

- **FPS per camera** = frames that reached the last point, divided by the measurement window. The criterion uses
  the **slowest camera**.
- **Latency** = last point minus `parse{i}`, per frame. p95 is computed over the pooled frames of all cameras.
  On Hailo the last point is after the detection export (`hailoexportfile`). On Qualcomm it is right after
  `qtimlqnn`, before the raw tensors are written out and before thresholding and NMS in C++. Neither includes
  the alarm decision itself, which runs in parallel and costs under 0.3 ms. The RTSP jitter buffer (50 ms),
  encoding in the camera and the network come on top in a real installation. Because the end points differ
  slightly, compare latencies between boards in tens of milliseconds, not single milliseconds.
- **CPU, memory, temperatures, clocks** are sampled from `/proc` and `/sys` every 0.5 s. On the Raspberry Pi the
  harness also records `vcgencmd get_throttled`.
- **Validity.** In zone-alarm mode: the number of frames `zonealarm` read against frames exported, the share of
  frames with an alarm (`alarm_ratio`, about 0.43–0.56 on the reference clip on every board), and on Qualcomm
  the count of "Graph execution failed" lines in the GStreamer log (`npu_exec_failures`).

Each level runs a warm-up, a 30 s measurement window and a cool-down. The pipeline is torn down between levels,
and every repetition is a new process. Per board ([tools/env](../tools/env)):

| Board | Warm-up / window / cool-down | Also |
|---|---|---|
| Raspberry Pi 5 (both) | 15 / 30 / 5 s | |
| Rubik Pi 3 | 20 / 30 / 5 s | decoders opened 0.5 s apart; fan forced to full speed; runs stopped with SIGINT |
| RB5 Gen2 | 30 / 30 / 3 s | decoders opened 0.5 s apart; `taskset -c 3-7`; interrupts pinned off cores 0–2 |

The longer warm-up on the Qualcomm boards covers the staggered start: at 36 cameras the last decoder opens 18 s
after the first (35 × 0.5 s).

## The criterion

A level of N cameras **passes** when:

1. the slowest camera delivers ≥ 14.25 FPS (95% of 15);
2. p95 latency ≤ 250 ms;
3. the pipeline reported no error, `zonealarm` read ≥ 97% of exported frames, `alarm_ratio` > 0, and no NPU
   execution was rejected;
4. (Raspberry Pi) there was no under-voltage, now or since boot, and no active throttling during the window.

A level is **held** when it passed in **3 out of 3** repetitions. The **limit** of a cell is the highest held
level. The level above it is measured too, to show what fails there. [analysis/limits.py](../analysis/limits.py)
applies exactly these rules to the result files.

## How a limit is found

[tools/find_limit.sh](../tools/find_limit.sh) starts one or two levels above the expected limit and walks down:

1. Run the level up to 3 times. The first failing repetition ends the level.
2. If a repetition failed, go one level down and repeat.
3. The first level that passes 3 times is the limit. The failing level above it stays in the results and shows
   what breaks there.

If the first level already passes, the limit may be higher, and the script says so. The Qualcomm series of the
study ran exactly like this. The Raspberry Pi series measured a few levels around the limit (H.264), or scanned
upward and then confirmed (H.265), with 3 repetitions at the limit and at the level above it. Both give the same
limit under the definition above. The scripts here use the descending walk for every board.

## Known limitations

- Limits come from 30 s windows. The final configurations were not held for hours.
- The test clip has a 1 s GOP and no B-frames. Real cameras usually use a longer GOP. Streams start staggered.
- Detection quality on the 640×360 sub-stream was not evaluated (no labelled data). On our clip the share of
  frames with an alarm on the sub-stream, relative to 1080p, is 0.84–1.19 without a consistent direction. That
  hints that the small stream does not change the alarm decision systematically, but it is not a quality test.
- On the RB5 Gen2, at 58 cameras, the sender serves 29 paths per codec, each read by two processes. The board
  decodes and analyses 58 independent streams, but they are not 58 physically different cameras.
- Power draw was not measured. The harness has hooks for a power meter (`gbench/hooks.py`).

## Software versions

| Board | OS | Accelerator software | GStreamer |
|---|---|---|---|
| RPi 5 + Hailo-8L | Raspberry Pi OS Trixie, kernel 6.18 | HailoRT 4.23.0, TAPPAS 5.1 | 1.26.2 |
| RPi 5 + Hailo-10H | Raspberry Pi OS Trixie, kernel 6.18 | HailoRT 5.5.0 | 1.26.2 |
| Rubik Pi 3 | Ubuntu 24.04 (kernel 6.8.0-1090-qcom) | QAIRT 2.49 | 1.24.2 (Qualcomm) |
| RB5 Gen2 | Ubuntu 22.04 image (kernel 5.15) | QAIRT 2.51, `qtimlqnn` built from the IM SDK sources | 1.20.3 |
