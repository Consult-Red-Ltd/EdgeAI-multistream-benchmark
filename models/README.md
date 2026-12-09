# Models

Two detectors, the same weights on every board, 640×640 input, 8-bit:

| | Hailo-8L | Hailo-10H | Rubik Pi 3 (HTP v68) | RB5 Gen2 (HTP v73) |
|---|---|---|---|---|
| YOLO26n | `yolo26n_h8l.hef` | `yolo26n_h10_v5.5.0.hef` | `libyolo26np_v68_perf.so` | `libyolo26np_perf.so` |
| YOLOv6n | `yolov6n_h8l.hef` | `yolov6n_h10_v5.5.0.hef` | `libyolov6np_v68_perf.so` | `libyolov6np_perf.so` |
| Source | Hailo Model Zoo v2.18 | Hailo Model Zoo v5.5.0 | built here | built here |

Everything goes to `models/out/` (not in git), where the configs look for it (`${EB_MODELS}`).

## Hailo

Precompiled HEFs from the Hailo Model Zoo, unchanged:

```bash
models/fetch_hailo.sh
```

The YOLOv6n HEFs include NMS (HailoRT applies it), and the standard TAPPAS post-process reads the result. YOLO26n
is NMS-free. Its
outputs are decoded by our `hailofilter` library ([tools/hailo_post](../tools/hailo_post), built by
`tools/build/rpi.sh`), which keeps only persons.

## Qualcomm

The vendor detection post-process (`qtimlvdetection`) costs about 11 ms of CPU per frame, so the Qualcomm models
output only what the alarm needs. [tools/zonealarm](../tools/zonealarm) `--raw-yolo` does the rest (threshold,
NMS, zone test):

- `boxes  [1,8400,4]`: xyxy in pixels of the 640×640 letterboxed input;
- `scores [1,8400]`: the person score.

Input: NHWC float RGB 0..1, `[1,640,640,3]`. Quantisation is W8A8: weights 8 bit per channel, activations 8 bit with
entropy calibration on 200 COCO val2017 images ([calib_coco_val2017.txt](calib_coco_val2017.txt)). Both boards get
the same quantised graph. Only the graph configuration compiled into the library differs.

### Build

On an x86-64 Linux machine (WSL works) with:

- QAIRT **2.49.40** (`QNN_SDK_ROOT`), and the Python environment its converter asks for (onnx, onnxruntime,
  numpy, pyyaml) active;
- a second Python environment for the YOLO26n export (`Y26_PYTHON`): ultralytics 8.4.x, torch, onnx,
  onnxruntime, opencv-python. We used ultralytics 8.4.216 and torch 2.15;
- a Python with `pip install ziglang` (`ZIG_PYTHON`) to cross-compile the libraries for aarch64.

```bash
models/get_calib.sh /tmp/calib                                  # the 200 calibration images (downloads val2017.zip, ~0.8 GB)
# already have the official val2017.zip? COCO_ZIP=/path/to/val2017.zip models/get_calib.sh /tmp/calib
curl -fLO https://hailo-model-zoo.s3.eu-west-2.amazonaws.com/ObjectDetection/Detection-COCO/yolo/yolov6n/pretrained/2023-05-31/yolov6n.zip
unzip yolov6n.zip -d /tmp/yolov6n                               # yolov6n.onnx
export QNN_SDK_ROOT=<QAIRT 2.49.40> Y26_PYTHON=<venv>/bin/python ZIG_PYTHON=<venv>/bin/python
models/build_qnn_models.sh /tmp/qnnwork /tmp/yolov6n/yolov6n.onnx /tmp/calib
```

`yolo26n.pt` is downloaded by Ultralytics on first use. The steps inside
[build_qnn_models.sh](build_qnn_models.sh):

1. [export_yolo26n.py](export_yolo26n.py) `--plain`: YOLO26n to ONNX with the one-to-one (NMS-free) head, boxes
   and scores as separate tensors. It also writes the calibration set as raw NHWC tensors, letterboxed like the
   pipeline does.
2. [prep_yolov6n.py](prep_yolov6n.py): the YOLOv6n ONNX is cut before decoding, with NHWC input. The script checks
   the decoded output against the original model.
3. [make_yolonas_layout.py](make_yolonas_layout.py): both models get two tensors, boxes (xyxy, pixels) and class
   scores. YOLOv6n box decoding moves into the graph. Boxes and scores stay separate on purpose: in one shared
   tensor the scores get the quantisation scale of pixel coordinates and collapse to zero.
4. [make_person_outputs.py](make_person_outputs.py): keep only the person score. That is 168 KB per frame
   instead of 2.8 MB.
5. [convert_pkg.sh](convert_pkg.sh): `qnn-onnx-converter` W8A8 into a QNN model package.
6. [patch_htp_cfg.py](patch_htp_cfg.py): `qtimlqnn` passes no graph configuration and never votes for DSP clocks.
   This compiles both into the model library: a burst performance vote, finalize optimisation level 3, and
   VTCM 8 MB on the v73 (RB5 Gen2) or the backend default on the v68 (Rubik Pi 3). Without it the graph ran 2–4×
   slower.
7. [xbuild_model.py](xbuild_model.py): cross-build `lib<name>.so` for aarch64 (glibc 2.36) with zig.
   [build_qnn_model_lib.sh](build_qnn_model_lib.sh) does the same natively on a board.

The library composes the graph at load time with the board's own QNN runtime (2.49 on the Rubik Pi 3, 2.51 on the
RB5 Gen2), so no context binary has to match the runtime version.

### Accuracy

Recall against the floating-point model is in [docs/METHOD.md](../docs/METHOD.md#models). The toolchain matters
with YOLO26n: one earlier 8-bit conversion detected nothing. The one-to-one head has score outliers, and a tensor
shared by boxes and scores gives the scores the scale of pixel coordinates. Either can zero the scores at 8 bits.
With separate tensors, the sigmoid in the graph and entropy calibration, the result is comparable to the Hailo
models.

## Licences

YOLO26n: Ultralytics, AGPL-3.0. YOLOv6n: Meituan, GPL-3.0, weights as published in the Hailo Model Zoo. The Hailo
HEFs come under the Hailo Model Zoo terms. None of them is redistributed here. The scripts download them, and the
models you build are subject to those licences.
