#!/usr/bin/env python3
"""PC-side stream source for the saturation benchmark.

  python sender.py prepare media/rush_hour_1080p25.y4m media/pedestrian_area_1080p25.y4m
      -> media/ref_1080p15_h264.mp4 + media/ref_1080p15_h265.mp4
         (CFR 15 fps, 1920x1080, closed GOP = 15 frames (1 s, typical for IP cameras), no B-frames, ~4 Mbit/s)

  python sender.py prepare-sub
      -> media/ref_360p15_h264.mp4 + media/ref_360p15_h265.mp4: the same clips transcoded to 640x360 (a camera's
         secondary "analytics" stream), same GOP / no B-frames, 512 kbit/s; served as codecs h264sub / h265sub

  python sender.py serve --streams 10 --codecs h264,h265
      -> starts MediaMTX and publishes rtsp://<pc>:8554/{h264|h265}/s{0..N-1}
         Each stream is the reference file looped with `-c copy` (no encoding on the PC => the
         sender cannot become the bottleneck at 10 streams) and paced in real time (-re).

Needs: ffmpeg on PATH, tools/mediamtx(.exe) (https://github.com/bluenviron/mediamtx/releases).
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MEDIA = os.path.join(HERE, "media")
FPS, GOP, BITRATE = 15, 15, "4M"


def ref_path(codec: str) -> str:
    if codec.endswith("sub"):                     # secondary stream, 640x360
        return os.path.join(MEDIA, f"ref_360p{FPS}_{codec[:-3]}.mp4")
    return os.path.join(MEDIA, f"ref_1080p{FPS}_{codec}.mp4")


SUB_BITRATE = "512k"


def prepare_sub() -> None:
    """640x360 secondary stream from the 1080p reference clips (same content, same GOP rules, ~typical sub-stream rate)."""
    rate = ["-b:v", SUB_BITRATE, "-maxrate", SUB_BITRATE, "-bufsize", SUB_BITRATE]
    for c in ("h264", "h265"):
        common = ["nice", "-n", "19", "ffmpeg", "-y", "-v", "warning", "-stats", "-i", ref_path(c), "-an",
                  "-vf", "scale=640:360:flags=lanczos,setsar=1", "-r", str(FPS), "-fps_mode", "cfr", "-pix_fmt", "yuv420p"]
        if c == "h264":
            enc = ["-c:v", "libx264", "-profile:v", "main", "-preset", "medium", "-bf", "0", "-g", str(GOP),
                   "-keyint_min", str(GOP), "-sc_threshold", "0", "-threads", "2"]
        else:
            enc = ["-c:v", "libx265", "-preset", "medium", "-tag:v", "hvc1", "-x265-params",
                   f"keyint={GOP}:min-keyint={GOP}:bframes=0:scenecut=0:repeat-headers=1:pools=2:log-level=warning"]
        subprocess.run(common + enc + rate + [ref_path(c + "sub")], check=True)
        subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name,width,height,r_frame_rate,nb_frames,bit_rate", "-of", "default=nw=1",
                        ref_path(c + "sub")])


def prepare(sources: list[str]) -> None:
    inputs: list[str] = []
    for s in sources:
        inputs += ["-i", s]
    n = len(sources)
    scale = "".join(
        f"[{k}:v]scale=1920:1080:flags=lanczos,setsar=1,fps={FPS}[v{k}];" for k in range(n))
    concat = "".join(f"[v{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0[v]"
    flt = scale + concat
    common = ["ffmpeg", "-y", "-v", "warning", "-stats", *inputs, "-filter_complex", flt,
              "-map", "[v]", "-an", "-r", str(FPS), "-fps_mode", "cfr", "-pix_fmt", "yuv420p"]
    rate = ["-b:v", BITRATE, "-maxrate", BITRATE, "-bufsize", BITRATE]
    subprocess.run(common + ["-c:v", "libx264", "-profile:v", "main", "-preset", "medium",
                             "-bf", "0", "-g", str(GOP), "-keyint_min", str(GOP),
                             "-sc_threshold", "0", *rate, ref_path("h264")], check=True)
    subprocess.run(common + ["-c:v", "libx265", "-preset", "medium", "-tag:v", "hvc1",
                             "-x265-params",
                             f"keyint={GOP}:min-keyint={GOP}:bframes=0:scenecut=0:repeat-headers=1:log-level=warning",
                             *rate, ref_path("h265")], check=True)
    for c in ("h264", "h265"):
        subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name,profile,width,height,r_frame_rate,nb_frames,bit_rate",
                        "-of", "default=nw=1", ref_path(c)])


def serve(codecs: list[str], streams: int, port: int) -> None:
    exe = shutil.which("mediamtx") or os.path.join(
        HERE, "tools", "mediamtx.exe" if os.name == "nt" else "mediamtx")
    procs: list[subprocess.Popen] = []

    def shutdown(*_a: object) -> None:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    env = dict(os.environ, MTX_RTSPADDRESS=f":{port}", MTX_HLS="no", MTX_WEBRTC="no", MTX_SRT="no",
               MTX_RTMP="no", MTX_API="no", MTX_METRICS="no", MTX_PLAYBACK="no",
               MTX_RTSPTRANSPORTS="tcp", MTX_LOGLEVEL="warn", MTX_WRITEQUEUESIZE="2048")
    # Without a config file MediaMTX only accepts pre-declared paths ("path 'x' is not configured").
    cfg = os.path.join(HERE, "mediamtx_gbench.yml")
    with open(cfg, "w") as f:
        f.write("paths:\n  all_others:\n")
    procs.append(subprocess.Popen([exe, cfg], env=env, cwd=os.path.dirname(exe)))
    time.sleep(2)
    for c in codecs:
        f = ref_path(c)
        if not os.path.exists(f):
            sys.exit(f"missing {f}: run `sender.py prepare ...` first")
        for k in range(streams):
            procs.append(subprocess.Popen(
                ["ffmpeg", "-v", "error", "-re", "-stream_loop", "-1", "-i", f, "-c", "copy",
                 "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{port}/{c}/s{k}"]))
            time.sleep(0.15)
    print(f"serving {streams} stream(s) x {codecs} on rtsp://<this-pc>:{port}/<codec>/s<k>   (Ctrl+C to stop)")
    print("Make sure inbound TCP %d is reachable from the board under test (host firewall!)." % port)
    while True:
        time.sleep(5)
        dead = [p for p in procs if p.poll() is not None]
        if dead:
            print(f"WARNING: {len(dead)} sender process(es) exited", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("sources", nargs="+")
    sub.add_parser("prepare-sub")
    s = sub.add_parser("serve")
    s.add_argument("--streams", type=int, default=10)
    s.add_argument("--codecs", default="h264,h265")
    s.add_argument("--port", type=int, default=8554)
    a = ap.parse_args()
    if a.cmd == "prepare":
        prepare(a.sources)
    elif a.cmd == "prepare-sub":
        prepare_sub()
    else:
        serve(a.codecs.split(","), a.streams, a.port)


if __name__ == "__main__":
    main()
