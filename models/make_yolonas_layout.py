#!/usr/bin/env python
"""Re-shape YOLO26n / YOLOv6n ONNX outputs to the layout of Qualcomm's ready detection post-processing
(`qtimlvdetection module=yolo-nas`): two separate tensors
    boxes  [1, 8400, 4]   xyxy in input pixels (640x640 letterbox)
    scores [1, 8400, 80]  class probabilities
Separate tensors on purpose: one shared [.,8400,84] tensor would give the scores the quantisation scale of pixel
coordinates (a known INT8 pitfall: the scores collapse to zero).

  python make_yolonas_layout.py y26 <yolo26n_640_plain.onnx> <out.onnx>     # boxes 0..1 -> x640
  python make_yolonas_layout.py v6  <yolov6n_heads_nhwc.onnx> <out.onnx> [<yolov6n.onnx original, for the check>]
      v6: box decode moved into the graph (cx=(x+gx)*s, cy=(y+gy)*s, w=exp(lw)*s, h=exp(lh)*s), scores = obj*cls
Input stays NHWC float RGB 0..1, as in the shipped builds."""
import sys
import numpy as np
import onnx
from onnx import helper, numpy_helper, TensorProto

kind, src, out = sys.argv[1:4]
m = onnx.load(src)
g = m.graph
init = list(g.initializer)
nodes = list(g.node)


def const(name, arr):
    init.append(numpy_helper.from_array(np.asarray(arr), name))
    return name


def out_vi(name, c):
    return helper.make_tensor_value_info(name, TensorProto.FLOAT, [1, 8400, c])


if kind == "y26":
    names = [o.name for o in g.output]
    bname = next(o.name for o in g.output if o.type.tensor_type.shape.dim[-1].dim_value == 4)
    sname = next(o.name for o in g.output if o.type.tensor_type.shape.dim[-1].dim_value == 80)
    # rename the producers' outputs, then add boxes = old_boxes * 640, scores = identity
    for n in nodes:
        n.output[:] = [{bname: "boxes_norm", sname: "scores_raw"}.get(o, o) for o in n.output]
        n.input[:] = [{bname: "boxes_norm", sname: "scores_raw"}.get(i, i) for i in n.input]
    nodes.append(helper.make_node("Mul", ["boxes_norm", const("px640", np.array(640.0, np.float32))], ["boxes"], name="boxes_px"))
    nodes.append(helper.make_node("Identity", ["scores_raw"], ["scores"], name="scores_id"))
elif kind == "v6":
    # anchor grid in the row-by-row order of prep_yolov6n.py: stride 8 (80x80), 16 (40x40), 32 (20x20)
    gxy, st = [], []
    for s, hw in ((8, 80), (16, 40), (32, 20)):
        gy, gx = np.meshgrid(np.arange(hw), np.arange(hw), indexing="ij")
        gxy.append(np.stack([gx.ravel(), gy.ravel()], 1))
        st.append(np.full((hw * hw, 1), s))
    G = np.concatenate(gxy).astype(np.float32)[None]          # [1,8400,2]
    S = np.concatenate(st).astype(np.float32)[None]           # [1,8400,1]
    const("grid", G); const("stride", S); const("half", np.array(0.5, np.float32))
    const("s0", np.array([0], np.int64)); const("s2", np.array([2], np.int64)); const("s4", np.array([4], np.int64))
    const("ax2", np.array([2], np.int64))
    nodes += [
        helper.make_node("Slice", ["reg", "s0", "s2", "ax2"], ["reg_xy"], name="reg_xy"),
        helper.make_node("Slice", ["reg", "s2", "s4", "ax2"], ["reg_wh"], name="reg_wh"),
        helper.make_node("Add", ["reg_xy", "grid"], ["cxy_g"], name="cxy_g"),
        helper.make_node("Mul", ["cxy_g", "stride"], ["cxy"], name="cxy"),
        helper.make_node("Exp", ["reg_wh"], ["wh_g"], name="wh_g"),
        helper.make_node("Mul", ["wh_g", "stride"], ["wh"], name="wh"),
        helper.make_node("Mul", ["wh", "half"], ["wh2"], name="wh2"),
        helper.make_node("Sub", ["cxy", "wh2"], ["xy1"], name="xy1"),
        helper.make_node("Add", ["cxy", "wh2"], ["xy2"], name="xy2"),
        helper.make_node("Concat", ["xy1", "xy2"], ["boxes"], axis=2, name="boxes"),
        helper.make_node("Mul", ["obj", "cls"], ["scores"], name="scores"),
    ]
else:
    sys.exit("kind must be y26 or v6")

graph = helper.make_graph(nodes, g.name + "_yolonas", list(g.input), [out_vi("boxes", 4), out_vi("scores", 80)], init)
mm = helper.make_model(graph, opset_imports=list(m.opset_import))
mm.ir_version = m.ir_version
onnx.checker.check_model(mm)
onnx.save(mm, out)
print("saved", out)

# --- conformance check (float, onnxruntime)
import onnxruntime as ort
rng = np.random.default_rng(0)
x = rng.random((1, 640, 640, 3), dtype=np.float32)
b, s = ort.InferenceSession(out).run(["boxes", "scores"], {"images": x})
print("boxes", b.shape, "range", float(b.min()), float(b.max()), " scores", s.shape, "range", float(s.min()), float(s.max()))
if kind == "y26":
    ref = dict(zip([o.name for o in ort.InferenceSession(src).get_outputs()], ort.InferenceSession(src).run(None, {"images": x})))
    rb = next(v for v in ref.values() if v.shape[-1] == 4)
    rs = next(v for v in ref.values() if v.shape[-1] == 80)
    print("max|boxes - ref*640|", float(np.abs(b - rb * 640).max()), " max|scores - ref|", float(np.abs(s - rs).max()))
elif len(sys.argv) > 4:
    o = ort.InferenceSession(sys.argv[4]).run(None, {"image_arrays": x.transpose(0, 3, 1, 2)})[0][0]   # [8400,85] cx,cy,w,h,obj,cls
    rxyxy = np.concatenate([o[:, :2] - o[:, 2:4] / 2, o[:, :2] + o[:, 2:4] / 2], 1)
    print("max|boxes - original|", float(np.abs(b[0] - rxyxy).max()),
          " max|scores - obj*cls original|", float(np.abs(s[0] - o[:, 4:5] * o[:, 5:]).max()))
