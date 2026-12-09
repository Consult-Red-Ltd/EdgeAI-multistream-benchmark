#!/usr/bin/env python
"""YOLOv6n (Hailo Model Zoo v2.18 weights, ObjectDetection/Detection-COCO/yolo/yolov6n/pretrained/2023-05-31/yolov6n.zip)
-> HTP-friendly ONNX: NHWC float 0..1 RGB input, graph cut BEFORE decoding (as in Hailo's nms_config), 3 outputs:
  reg [1,8400,4]  raw (x,y,logw,logh) in grid units,   obj [1,8400,1] sigmoid,   cls [1,8400,80] sigmoid
Anchor order: stride 8 scale (80x80, row by row), then 16 (40x40), then 32 (20x20).
Host: cx=(x+gx)*s, cy=(y+gy)*s, w=exp(logw)*s, h=exp(logh)*s, score=obj*cls   (confirmed numerically vs the original ONNX).
python prep_yolov6n.py <yolov6n.onnx> <out.onnx>   (also runs a conformance test against the original)
The zip is published under GPL-3.0 (YOLOv6 by Meituan); it is downloaded, not redistributed here."""
import sys, numpy as np, onnx
from onnx import helper, TensorProto, numpy_helper
src, out = sys.argv[1:3]
m = onnx.load(src); g = m.graph
W = {i.name: numpy_helper.to_array(i) for i in g.initializer}
heads = {"cls": [], "reg": [], "obj": []}
for n in g.node:
    if n.op_type == "Conv":
        w = W[n.input[1]]
        if w.shape[1] >= 32 and w.shape[2:] == (1, 1) and w.shape[0] in (80, 4, 1):
            heads[{80: "cls", 4: "reg", 1: "obj"}[w.shape[0]]].append(n.output[0])
sig = {n.input[0]: n.output[0] for n in g.node if n.op_type == "Sigmoid"}
outs = {"cls": [sig[t] for t in heads["cls"]], "obj": [sig[t] for t in heads["obj"]], "reg": heads["reg"]}
print("tensors:", outs)
tmp = out + ".cut.onnx"
onnx.utils.extract_model(src, tmp, ["image_arrays"], sum(outs.values(), []))
c = onnx.load(tmp); cg = c.graph
nodes = list(cg.node); inits = list(cg.initializer)
# NHWC -> NCHW input
nodes.insert(0, helper.make_node("Transpose", ["images"], ["image_arrays"], perm=[0, 3, 1, 2], name="in_nhwc2nchw"))
final = []
for kind, ch in (("reg", 4), ("obj", 1), ("cls", 80)):
    flat = []
    for i, t in enumerate(outs[kind]):
        nodes.append(helper.make_node("Transpose", [t], [f"{kind}{i}_nhwc"], perm=[0, 2, 3, 1], name=f"{kind}{i}_t"))
        shp = f"{kind}_shape"
        if shp not in {x.name for x in inits}: inits.append(numpy_helper.from_array(np.array([1, -1, ch], np.int64), shp))
        nodes.append(helper.make_node("Reshape", [f"{kind}{i}_nhwc", shp], [f"{kind}{i}_flat"], name=f"{kind}{i}_r")); flat.append(f"{kind}{i}_flat")
    nodes.append(helper.make_node("Concat", flat, [kind], axis=1, name=f"{kind}_cat")); final.append(kind)
graph = helper.make_graph(nodes, "yolov6n_heads", [helper.make_tensor_value_info("images", TensorProto.FLOAT, [1, 640, 640, 3])],
    [helper.make_tensor_value_info(k, TensorProto.FLOAT, [1, 8400, {"reg": 4, "obj": 1, "cls": 80}[k]]) for k in final], inits)
mm = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 12)]); mm.ir_version = 7
onnx.checker.check_model(mm); onnx.save(mm, out); print("saved", out)

# --- decoding conformance test against the original
import onnxruntime as ort
def decode(reg, obj, cls):
    xs = []
    for s, hw in ((8, 80), (16, 40), (32, 20)):
        gy, gx = np.meshgrid(np.arange(hw), np.arange(hw), indexing="ij"); xs.append(np.stack([gx.ravel(), gy.ravel(), np.full(hw * hw, s)], 1))
    a = np.concatenate(xs).astype(np.float32); r = reg[0]
    return np.concatenate([(r[:, :2] + a[:, :2]) * a[:, 2:], np.exp(r[:, 2:]) * a[:, 2:], obj[0], obj[0] * 0 + cls[0] * 0 + cls[0]], 1)  # xywh, obj, cls
rng = np.random.default_rng(0); x = rng.random((1, 640, 640, 3), dtype=np.float32)
o = ort.InferenceSession(src).run(None, {"image_arrays": x.transpose(0, 3, 1, 2)})[0][0]   # [8400,85]
reg, obj, cls = ort.InferenceSession(out).run(None, {"images": x})
d = decode(reg, obj, cls)
print("max|xywh|", np.abs(d[:, :4] - o[:, :4]).max(), " max|obj|", np.abs(d[:, 4] - o[:, 4]).max(), " max|cls|", np.abs(d[:, 5:] - o[:, 5:]).max())
