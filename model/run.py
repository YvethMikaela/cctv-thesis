"""
Run the live pipeline on all cameras in the config and send results to the backend.

Start the backend first (from the backend/ folder):
    uvicorn main:app --host 0.0.0.0 --port 8000

Set the pipeline key (the same value as the backend's PIPELINE_API_KEY, found
in backend/app_secrets.json) and, for the CCTV, the camera URL:
    PowerShell:  $env:PIPELINE_API_KEY = "..."
                 $env:CCTV_URL = "rtsp://192.168.1.10:554/..."

Then, from this folder:
    python run.py --show
    python run.py --source "Camera A=clips/a.mp4" --source "Camera B=clips/b.mp4" --show
    python run.py --no-send --show                    # AI only, no backend

Nothing is recorded until a monitoring session is running. The professor
starts it in the mobile app. Each camera runs in its own thread with its own pose
model and tracker; track IDs are per camera and are never merged.
"""
import argparse
import os
import threading
import time

import cv2

from src.capture import read_frames
from src.config import load_config
from src.pipeline import Pipeline

parser = argparse.ArgumentParser()
parser.add_argument("--config", default="configs/config.yaml")
parser.add_argument("--source", action="append", default=[], metavar="NAME=SOURCE",
                    help='override one camera source, e.g. --source "Camera A=clips/a.mp4"')
parser.add_argument("--show", action="store_true", help="show a preview window per camera")
parser.add_argument("--no-send", action="store_true", help="do not send anything to the backend")
args = parser.parse_args()

config = load_config(args.config)
cameras = [dict(c) for c in config["cameras"]]
for override in args.source:
    name, _, source = override.partition("=")
    matches = [c for c in cameras if c["name"] == name]
    if not matches:
        parser.error(f'no camera named "{name}" in {args.config}')
    matches[0]["source"] = source
for camera in cameras:
    # "env:CCTV_URL" in the config = read the source from that environment
    # variable, so the CCTV password is never written in a file.
    source = camera["source"]
    if isinstance(source, str) and source.startswith("env:"):
        camera["source"] = os.environ.get(source[4:], "")
        if not camera["source"]:
            parser.error(f'{camera["name"]}: set the {source[4:]} environment variable first')

client = None
if not args.no_send:
    from src.backend_link import BackendClient, CameraLink
    api_key = os.environ.get("PIPELINE_API_KEY")
    if not api_key:
        parser.error("set PIPELINE_API_KEY first (see the top of run.py), or use --no-send")
    client = BackendClient(config["backend"]["url"], api_key=api_key)
    client.refresh_session()
    client.start()

stop = threading.Event()
latest = {}  # camera name -> annotated frame, shown by the main thread


def draw(frame, detections):
    for d in detections:
        x1, y1, x2, y2 = [int(v) for v in d["box"]]
        if d["head"] == "calibrating":
            text, flagged = "calibrating", False
        else:
            labels = [label for label in (d["head"], d["body"]) if label != "normal"]
            text, flagged = (" + ".join(labels) if labels else "normal"), bool(labels)
        color = (0, 0, 255) if flagged else (0, 200, 0)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        cv2.putText(frame, f"{d['track_id']}: {text}", (x1, max(y1 - 8, 15)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)


def camera_worker(camera):
    name = camera["name"]
    pipeline = Pipeline(config, save_files=False, camera_name=name)
    link = None
    if client is not None:
        link = CameraLink(client, name, config["evidence"]["dir"],
                          config["backend"].get("detections_interval_seconds", 0.5),
                          save_clips=config["evidence"].get("save_clips", True))
        link.set_status("online")

    frame_count, total_latency = 0, 0.0
    window_start = time.perf_counter()
    run_start = time.time()
    try:
        for frame, timestamp in read_frames(camera["source"]):
            if stop.is_set():
                break
            start = time.perf_counter()
            _, detections = pipeline.process(frame, timestamp)
            if link is not None:
                # Live: timestamp is seconds since start. Video file: video time.
                link.observe(frame, detections, run_start + timestamp, pipeline.clip_buffer)
            total_latency += time.perf_counter() - start
            frame_count += 1

            if frame_count % 30 == 0:
                now = time.perf_counter()
                print(f"[{name}] FPS: {30 / (now - window_start):.1f} | "
                      f"avg latency: {total_latency / frame_count * 1000:.0f} ms | "
                      f"{pipeline.stage_report()}")
                window_start = now

            if args.show:
                draw(frame, detections)
                latest[name] = frame
    except RuntimeError as error:  # camera could not be opened
        print(f"[{name}] {error}")
    finally:
        print(f"[{name}] stopped after {frame_count} frames")
        if link is not None:
            link.set_status("offline")


threads = [threading.Thread(target=camera_worker, args=(c,), name=c["name"], daemon=True)
           for c in cameras]
for thread in threads:
    thread.start()

try:
    while any(t.is_alive() for t in threads):
        if args.show:
            for name, frame in list(latest.items()):
                cv2.imshow(f"COMPROCTOR - {name}", frame)
            if cv2.waitKey(30) & 0xFF == ord("q"):
                break
        else:
            time.sleep(0.2)
except KeyboardInterrupt:
    pass
finally:
    stop.set()
    for thread in threads:
        thread.join(timeout=5)
    if client is not None:
        client.close()
    if args.show:
        cv2.destroyAllWindows()
