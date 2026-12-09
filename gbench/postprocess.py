"""Zone-intrusion alarm: the application-level post-processing step (mode `full-alarm`).

Scenario: cameras watch a restricted area; the only question per frame is "is a person standing inside the zone?".
So instead of full multi-class NMS we do what such an application needs:
    person candidates (class 0, score > conf) -> foot point (bottom-centre of the box) -> point-in-polygon -> alarm.
NMS is not needed for a yes/no alarm (duplicates of one person do not change the answer), which keeps the step the
same for NMS-free YOLO26 and for YOLOv6.

Coordinates are normalised to the 640x640 letterboxed model input (the zone is defined there too, so no
un-letterboxing is needed). Default zone: lower-middle part of the picture.

Decoders (config `postprocess.decoders`, keyed by a substring of the model path):
    qnn_yolo26        FLOAT32 tensors boxes [8400,4] xyxy 0..1 + scores [8400,80] probabilities (any axis order)
    qnn_yolov6_raw    FLOAT32 reg [8400,4] raw (x,y,log w,log h in grid units) + obj [8400,1] + cls [8400,80] (Rubik)
    qnn_yolov6_dec    FLOAT32 [8400,85] cx,cy,w,h in px + obj + cls (original YOLOv6n graph, QCS8550 TFLite)
    native_yolo26 / native_yolov6raw
                      same decoders as above, but implemented in C (a GStreamer element placed before the appsink;
                      not part of this repository); Python only reads the decision from the buffer (full-alarm-native)
    hailo_det         HailoDetection objects put into the HailoROI by a hailofilter .so (RPi): YOLOv6n via the
                      stock TAPPAS NMS parser (NMS on chip), YOLO26n via tools/hailo_post/hailo_yolo26_person.cpp (raw heads)
"""
from __future__ import annotations

import re
from typing import Any, Optional

import numpy as np

S = 640.0
DEFAULT_ZONE = [[0.20, 0.50], [0.80, 0.50], [0.80, 0.78], [0.20, 0.78]]  # letterbox-normalised polygon


def _grid():
    gx, gy, st = [], [], []
    for hw, s in ((80, 8), (40, 16), (20, 32)):
        yy, xx = np.meshgrid(np.arange(hw, dtype=np.float32), np.arange(hw, dtype=np.float32), indexing="ij")
        gx.append(xx.ravel()); gy.append(yy.ravel()); st.append(np.full(hw * hw, s, np.float32))
    return np.concatenate(gx), np.concatenate(gy), np.concatenate(st)


GX, GY, ST = _grid()


def in_polygon(px: np.ndarray, py: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Vectorised ray casting; px, py arrays of points."""
    inside = np.zeros(px.shape, bool)
    n = len(poly)
    for k in range(n):
        x1, y1 = poly[k]
        x2, y2 = poly[(k + 1) % n]
        cross = ((y1 > py) != (y2 > py)) & (px < (x2 - x1) * (py - y1) / ((y2 - y1) + 1e-12) + x1)
        inside ^= cross
    return inside


_DIMS_RE = re.compile(r"<\s*((?:\(int\)\d+\s*,?\s*)+)>")


def tensor_shapes(caps_str: str) -> list[tuple[int, ...]]:
    """neural-network/tensors caps -> list of shapes, in tensor order."""
    m = re.search(r"dimensions=\(int\)<\s*(.*)>\s*,", caps_str) or re.search(r"dimensions=\(int\)<(.*)>", caps_str)
    body = m.group(1) if m else caps_str
    return [tuple(int(x) for x in re.findall(r"\(int\)(\d+)", g)) for g in _DIMS_RE.findall(body)]


def read_tensors(buf, caps_str: str, Gst) -> list[np.ndarray]:
    """FLOAT32 tensors of a Qualcomm ML buffer (one GstMemory per tensor, or one block split by shape)."""
    shapes = tensor_shapes(caps_str)
    out = []
    n_mem = buf.n_memory()
    if n_mem == len(shapes):
        for k, shp in enumerate(shapes):
            mem = buf.peek_memory(k)
            ok, info = mem.map(Gst.MapFlags.READ)
            if not ok:
                return []
            try:
                out.append(np.frombuffer(info.data, np.float32, count=int(np.prod(shp))).reshape(shp).copy())
            finally:
                mem.unmap(info)
    else:
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return []
        try:
            raw = np.frombuffer(info.data, np.float32)
            off = 0
            for shp in shapes:
                n = int(np.prod(shp))
                out.append(raw[off:off + n].reshape(shp).copy())
                off += n
        finally:
            buf.unmap(info)
    return out


def _anchors_first(t: np.ndarray) -> np.ndarray:
    """[1,A,C] or [1,C,A] -> [A,C] (A = 8400 anchors)."""
    t = t.reshape(t.shape[-2], t.shape[-1]) if t.ndim >= 2 else t
    return t.T if t.shape[0] < t.shape[1] else t


class ZoneAlarm:
    def __init__(self, cfg: dict[str, Any], model_path: str) -> None:
        self.conf = float(cfg.get("conf", 0.4))
        self.person = int(cfg.get("person_class", 0))
        self.zone = np.array(cfg.get("zone", DEFAULT_ZONE), np.float32)
        dec = cfg.get("decoders", {})
        self.kind: Optional[str] = next((v for k, v in dec.items() if k in model_path), None)
        if self.kind is None:
            raise ValueError(f"postprocess: no decoder for model {model_path} (decoders: {dec})")
        self._caps: dict[int, str] = {}

    # ---- per-decoder: return foot points (x, y) of person candidates, letterbox-normalised -------------------
    def _qnn_yolo26(self, ts):
        boxes = next(_anchors_first(t) for t in ts if 4 in t.shape[-2:])
        scores = next(_anchors_first(t) for t in ts if 80 in t.shape[-2:])
        keep = scores[:, self.person] > self.conf
        b = boxes[keep]
        return (b[:, 0] + b[:, 2]) / 2, b[:, 3]

    def _qnn_yolov6_raw(self, ts):
        reg = next(_anchors_first(t) for t in ts if 4 in t.shape[-2:])
        obj = next(_anchors_first(t) for t in ts if t.shape[-1] == 1 or (t.ndim >= 2 and t.shape[-2] == 1))
        cls = next(_anchors_first(t) for t in ts if 80 in t.shape[-2:])
        sc = obj.reshape(-1) * cls[:, self.person]
        k = np.nonzero(sc > self.conf)[0]
        cx = (reg[k, 0] + GX[k]) * ST[k]
        cy = (reg[k, 1] + GY[k]) * ST[k]
        h = np.exp(reg[k, 3]) * ST[k]
        return cx / S, (cy + h / 2) / S

    def _qnn_yolov6_dec(self, ts):
        t = _anchors_first(ts[0])
        sc = t[:, 4] * t[:, 5 + self.person]
        k = sc > self.conf
        return t[k, 0] / S, (t[k, 1] + t[k, 3] / 2) / S

    def _hailo_det(self, buf, Gst, hailo):
        # hailonet does not leave output tensors in the HailoROI; a hailofilter .so (stock TAPPAS NMS parser for
        # YOLOv6n, tools/hailo_post/hailo_yolo26_person.cpp for YOLO26n) turns them into HailoDetection objects first.
        fx, fy = [], []
        for d in hailo.get_roi_from_buffer(buf).get_objects_typed(hailo.HAILO_DETECTION):
            if d.get_label() != "person" or d.get_confidence() <= self.conf:
                continue
            b = d.get_bbox()
            fx.append(b.xmin() + b.width() / 2)
            fy.append(b.ymin() + b.height())
        return np.asarray(fx, np.float32), np.asarray(fy, np.float32)

    def process(self, i: int, sample, Gst, hailo=None) -> tuple[bool, int]:
        """Returns (alarm, n_person_candidates_in_zone)."""
        buf = sample.get_buffer()
        if self.kind.startswith("native"):
            # gbzonefilter (C) already decided; it stores the decision in GST_BUFFER_OFFSET (1 = alarm)
            return buf.offset == 1, 0
        if self.kind.startswith("hailo"):
            px, py = getattr(self, "_" + self.kind)(buf, Gst, hailo)
        else:
            if i not in self._caps:
                self._caps[i] = sample.get_caps().to_string()
            ts = read_tensors(buf, self._caps[i], Gst)
            if not ts:
                return False, 0
            px, py = getattr(self, "_" + self.kind)(ts)
        if len(px) == 0:
            return False, 0
        n = int(in_polygon(np.asarray(px, np.float32), np.asarray(py, np.float32), self.zone).sum())
        return n > 0, n
