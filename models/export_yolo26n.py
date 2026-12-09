#!/usr/bin/env python
"""YOLO26n (Ultralytics yolo26n.pt) -> ONNX with the one2one (NMS-free) head and two outputs, + calibration data.

  python export_yolo26n.py --plain <calib image dir> <out dir>

--plain is the variant used for the Qualcomm models: NHWC float RGB 0..1 input [1,640,640,3], sigmoid in the graph,
  boxes [1,8400,4] xyxy normalised to 0..1 of the 640x640 letterboxed input, scores [1,8400,80];
  writes <out>/yolo26n_640_plain.onnx, and the calibration set as <out>/calib_list.txt + <out>/raw/*.raw
  (first 200 *.jpg of the directory in name order, letterbox 640 with pad 114, as in the pipeline).
Without --plain: an older int8 TFLite variant (logit scores folded into a ReLU6 range); not used in the study.
"""
import sys, glob, os
import numpy as np, torch, cv2
from ultralytics import YOLO

PLAIN = "--plain" in sys.argv   # QNN: sigmoid in the graph, NHWC input, none of the int8 TFLite tricks
argv = [a for a in sys.argv[1:] if not a.startswith("--")]
calib_dir, out_dir = argv[0], argv[1]
os.makedirs(out_dir, exist_ok=True)
S = 640

def letterbox(img):
    h, w = img.shape[:2]
    r = min(S / h, S / w)
    nh, nw = round(h * r), round(w * r)
    im = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    out = np.full((S, S, 3), 114, np.uint8)
    top, left = (S - nh) // 2, (S - nw) // 2
    out[top:top + nh, left:left + nw] = im
    return out

# --- calibration: NHWC float32 RGB 0..1 (same letterbox/normalization as in the pipeline)
files = sorted(glob.glob(os.path.join(calib_dir, "*.jpg")))[:200]
cal = np.stack([letterbox(cv2.cvtColor(cv2.imread(f), cv2.COLOR_BGR2RGB)).astype(np.float32) / 255.0 for f in files])
np.save(os.path.join(out_dir, "calib_nhwc.npy"), cal)
if PLAIN:
    os.makedirs(os.path.join(out_dir, "raw"), exist_ok=True)
    with open(os.path.join(out_dir, "calib_list.txt"), "w") as lf:
        for n, a in enumerate(cal):
            rp = os.path.join(out_dir, "raw", f"{n:04d}.raw"); a.tofile(rp); lf.write(rp + "\n")
print("calib", cal.shape)

# --- model
from ultralytics.nn.modules.head import Detect
y = YOLO("yolo26n.pt")
net = y.model.eval().float()
head = net.model[-1]
print("one2one_cv2:", getattr(head, "one2one_cv2", None) is not None, "end2end:", head.end2end)
assert isinstance(head, Detect) and getattr(head, "one2one_cv2", None) is not None, "no one2one branch"
head.end2end = True
head.export = True
import types
def _inf_logits(self, x):  # logits instead of sigmoid(scores): sigmoid is computed on the host (monotonic, top-k unchanged)
    # NOTE: boxes (px, up to ~900) and scores are kept in SEPARATE tensors. A shared concat [.,84,.] + Slice
    # gave scores the INT8 scale of the boxes (~3.57) -> scores were zeroed out after quantization.
    self._db = self._get_decode_boxes(x); self._sc = x["scores"]
    return torch.cat((self._db, self._sc), 1)
if not PLAIN:
    head._inference = types.MethodType(_inf_logits, head)
else:
    def _inf_plain(self, x):   # like the original (sigmoid), but boxes/scores stay in separate tensors
        self._db = self._get_decode_boxes(x); self._sc = x["scores"].sigmoid()
        return torch.cat((self._db, self._sc), 1)
    head._inference = types.MethodType(_inf_plain, head)

# one2one logits have outliers down to -128 -> an INT8 per-tensor scale of ~4 ruins the result. We fold into the last conv
# the shift+scale and add a ReLU6 (fused with the conv): out = clamp((logit+8)*6/16, 0, 6)
#   host: logit = out*16/6 - 8 ; conf = sigmoid(logit)   (logit range [-8, 8], step ~0.06)
K = 6.0 / 16.0
for i in (range(len(head.one2one_cv3)) if not PLAIN else []):
    conv = head.one2one_cv3[i][-1]
    assert isinstance(conv, torch.nn.Conv2d) and conv.bias is not None
    with torch.no_grad():
        conv.weight.mul_(K); conv.bias.copy_((conv.bias + 8.0) * K)
    head.one2one_cv3[i] = torch.nn.Sequential(head.one2one_cv3[i], torch.nn.ReLU6())

class Wrap(torch.nn.Module):
    def __init__(self, m):
        super().__init__(); self.m = m
    def forward(self, x):
        head.postprocess = lambda p: p  # skip top-k in the graph (poor on HTP)
        if PLAIN: x = x.permute(0, 3, 1, 2)   # NHWC input
        p = self.m(x)                    # [B, 8400, 84]: xyxy px + sigmoid scores
        boxes = head._db.permute(0, 2, 1) / float(S)
        scores = head._sc.permute(0, 2, 1)  # clamp((logit+8)*6/16,0,6)
        return boxes, scores

w = Wrap(net)
x = torch.zeros(1, S, S, 3) if PLAIN else torch.zeros(1, 3, S, S)
with torch.no_grad():
    b, s = w(x)
print("out", b.shape, s.shape)
torch.onnx.export(w, x, os.path.join(out_dir, "yolo26n_640_plain.onnx" if PLAIN else "yolo26n_640.onnx"), opset_version=17,
                  input_names=["images"], output_names=["boxes", "scores"], dynamo=False)
print("ok")
