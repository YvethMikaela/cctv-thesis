"""
Run the live pipeline.

    python run.py --show
    python run.py --source data/clips/k1.mp4 --show
    python run.py --config configs/cam02.yaml --show     # one run.py per camera

Set COMPROCTOR_PIPELINE_KEY in this shell to the backend's pipeline key first.
"""
import argparse
import time

import cv2

from src.backend_client import BackendClient
from src.capture import read_frames
from src.config import load_config
from src.events import API_KEY, send_event
from src.pipeline import Pipeline
from src.workdir import work_from_model_dir

parser = argparse.ArgumentParser()
parser.add_argument("--config", default="configs/config.yaml")
parser.add_argument("--source", default=None, help="overrides camera.source in the config")
parser.add_argument("--show", action="store_true", help="show a preview window")
parser.add_argument("--no-send", action="store_true", help="do not send anything to the backend")
args = parser.parse_args()

work_from_model_dir(args, parser, ["config", "source"])   # works from any folder

config = load_config(args.config)
source = args.source if args.source is not None else config["camera"]["source"]
pipeline = Pipeline(config)

client = None
if not args.no_send:
    if not API_KEY:
        print("[warning] COMPROCTOR_PIPELINE_KEY is not set: the backend will answer 401")
    api = config["api"]
    client = BackendClient(api.get("base_url", api["url"].rsplit("/events", 1)[0]),
                           camera_name=config["camera"]["id"],
                           batches_per_second=api.get("batches_per_second", 5))
    client.start()


def draw(frame, detections):
    for d in detections:
        x1, y1, x2, y2 = [int(v) for v in d["box"]]
        if d["head"] == "calibrating":
            text, alert = "calibrating", False
        else:
            flagged = [label for label in (d["head"], d["body"]) if label != "normal"]
            text, alert = (" + ".join(flagged) if flagged else "normal"), bool(flagged)
        color = (0, 0, 255) if alert else (0, 200, 0)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        cv2.putText(frame, f"{d['track_id']}: {text}", (x1, max(y1 - 8, 15)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)


frame_count, total_latency = 0, 0.0
fps_window_start = time.perf_counter()

on_lost = client.report_offline if client else None
for frame, timestamp in read_frames(source, on_lost=on_lost):
    start = time.perf_counter()
    events, detections = pipeline.process(frame, timestamp)
    if client:
        client.submit(frame, detections)   # before draw(): the evidence must not show the preview overlay
    total_latency += time.perf_counter() - start
    frame_count += 1

    for event in events:
        print(f"[ALERT] {event['timestamp']} ID {event['track_id']} seat {event['seat_id']} "
              f"-> {event['behavior']} ({event['confidence']})")
        if client:
            send_event(config["api"]["url"], event)

    if frame_count % 30 == 0:
        now = time.perf_counter()
        print(f"FPS: {30 / (now - fps_window_start):.1f} | "
              f"avg latency: {total_latency / frame_count * 1000:.0f} ms | "
              f"{pipeline.stage_report()}")
        fps_window_start = now

    if args.show:
        draw(frame, detections)
        cv2.imshow("COMPROCTOR", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

if client:
    client.close()
cv2.destroyAllWindows()
