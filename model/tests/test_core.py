"""
Quick self-test with synthetic keypoints (no camera, no YOLO weights needed).

    python tests/test_core.py
"""
import os
import runpy
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import cv2
import numpy as np
import pandas as pd
import yaml

from src.classifier import load_classifier, predict_behavior, train_classifier
from src.features import (BODY_FEATURES, FEATURE_NAMES, HEAD_FEATURES, L_ELBOW, L_SHOULDER, L_WRIST,
                          NOSE, R_ELBOW, R_SHOULDER, R_WRIST, Baseline, extract_features)
from src.seatmap import SeatMapper
from src.temporal import EventFilter

TMP = tempfile.mkdtemp()


def make_person(nose_dx=0.0, right_reach=0.0, shift_x=0.0):
    """Synthetic upper body. nose_dx turns the head, right_reach extends the right arm sideways."""
    xy = np.zeros((17, 2))
    conf = np.ones(17)
    xy[L_SHOULDER] = [100 + shift_x, 200]
    xy[R_SHOULDER] = [200 + shift_x, 200]
    xy[NOSE] = [150 + nose_dx + shift_x, 150]
    xy[L_ELBOW] = [90 + shift_x, 260]
    xy[L_WRIST] = [90 + shift_x, 320]
    if right_reach:
        xy[R_ELBOW] = [200 + shift_x + right_reach / 2, 200]
        xy[R_WRIST] = [200 + shift_x + right_reach, 200]
    else:
        xy[R_ELBOW] = [210 + shift_x, 260]
        xy[R_WRIST] = [210 + shift_x, 320]
    return xy, conf


# ---------- features ----------
xy, conf = make_person()
features = extract_features(xy, conf)
assert len(features) == len(FEATURE_NAMES)
assert set(HEAD_FEATURES) <= set(FEATURE_NAMES) and set(BODY_FEATURES) <= set(FEATURE_NAMES)
assert abs(features[0]) < 1e-3
assert extract_features(*make_person(40))[0] > 0.3
low_conf = conf.copy()
low_conf[L_SHOULDER] = 0.1
assert extract_features(xy, low_conf) is None

baseline = Baseline(5)
for _ in range(5):
    baseline.add(xy, conf, 0.3)
assert baseline.ready
moved_xy, _ = make_person(shift_x=30)
assert extract_features(moved_xy, conf, baseline.values)[FEATURE_NAMES.index("lean")] > 0.2

# neighbor to the right at +200 px: leaning right is leaning TOWARD the neighbor
neighbor_mid = np.array([350.0, 200.0])
f = extract_features(moved_xy, conf, baseline.values, 0.3, [neighbor_mid])
assert f[FEATURE_NAMES.index("lean_toward_neighbor")] > 0.2
assert f[FEATURE_NAMES.index("neighbor_gap")] < 10
f_none = extract_features(moved_xy, conf, baseline.values, 0.3, [])
assert f_none[FEATURE_NAMES.index("neighbor_gap")] == 10.0
print("features OK")

# ---------- majority-vote filter ----------
flt = EventFilter(window_frames=10, vote_ratio=0.8, cooldown_frames=20)
noisy = ["head_left"] * 4 + ["head_right"] + ["head_left"] * 5   # one flicker must not break it
results = [flt.update(1, label, 0.9) for label in noisy]
assert results[:-1] == [None] * 9 and results[-1][0] == "head_left", results
assert all(flt.update(1, "head_left", 0.9) is None for _ in range(15))   # cooldown
flt2 = EventFilter(10, 0.8, 20)
assert all(flt2.update(1, "normal") is None for _ in range(30))
flt3 = EventFilter(10, 0.8, 20)
mixed = ["head_left", "head_right"] * 10
assert all(flt3.update(1, label) is None for label in mixed)
print("temporal OK")

# ---------- seat map ----------
mapper = SeatMapper([[0, 0], [600, 0], [600, 600], [0, 600]], 6, 6)
assert mapper.seat_for_box([0, 0, 100, 100]) == "R1-C1"
assert mapper.seat_for_box([500, 500, 600, 600]) == "R6-C6"
assert mapper.seat_for_box([900, 900, 950, 950]) is None
print("seatmap OK")

# ---------- train head + body classifiers on synthetic data ----------
rng = np.random.default_rng(0)
rows = []
for participant in range(6):
    for head, body, kwargs in [("normal", "normal", {}),
                               ("head_left", "normal", {"nose_dx": -45}),
                               ("head_right", "normal", {"nose_dx": 45}),
                               ("normal", "arm_extended", {"right_reach": 120})]:
        for _ in range(20):
            noisy_kwargs = {k: v + rng.normal(0, 3) for k, v in kwargs.items()}
            xy, conf = make_person(**noisy_kwargs)
            feats = extract_features(xy + rng.normal(0, 1, xy.shape), conf)
            rows.append(feats + [head, body, f"P{participant}"])
dataset = os.path.join(TMP, "keypoints.csv")
pd.DataFrame(rows, columns=FEATURE_NAMES + ["head_label", "body_label", "participant"]).to_csv(dataset, index=False)

head_path, body_path = os.path.join(TMP, "head.joblib"), os.path.join(TMP, "body.joblib")
train_classifier(dataset, "head_label", HEAD_FEATURES, head_path, os.path.join(TMP, "eval", "head"))
train_classifier(dataset, "body_label", BODY_FEATURES, body_path, os.path.join(TMP, "eval", "body"))
for name in ("classification_report.txt", "metrics.csv", "confusion_matrix.png", "test_results.csv"):
    assert os.path.exists(os.path.join(TMP, "eval", "head", name)), name

head_clf, body_clf = load_classifier(head_path), load_classifier(body_path)
assert predict_behavior(head_clf, extract_features(*make_person(nose_dx=-45)))[0] == "head_left"
assert predict_behavior(body_clf, extract_features(*make_person(right_reach=120)))[0] == "arm_extended"
from src.classifier import predict_batch
samples = [extract_features(*make_person(nose_dx=dx)) for dx in (-45, 0, 45, -40, 40)]
one_by_one = [predict_behavior(head_clf, f) for f in samples]
in_batch = predict_batch(head_clf, samples)
assert [label for label, _ in one_by_one] == [label for label, _ in in_batch]
assert np.allclose([c for _, c in one_by_one], [c for _, c in in_batch])
assert predict_batch(head_clf, []) == []
print("batch prediction matches one-by-one OK")
print("classifiers OK")

# ---------- video conversion ----------
import src.video_convert as video_convert

readable = os.path.join(TMP, "readable.mp4")
writer = cv2.VideoWriter(readable, cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 120))
for i in range(30):
    writer.write(np.full((120, 160, 3), 100, np.uint8))
writer.release()
assert video_convert.ensure_readable(readable) == readable          # readable video: left alone
assert video_convert.ensure_readable(readable, "never") == readable

if video_convert.find_ffmpeg():
    real_can_read = video_convert.can_read
    original_name = os.path.join(TMP, "iphone.mov")
    os.replace(readable, original_name)
    video_convert.can_read = lambda path: path.endswith("_h264.mp4") and real_can_read(path)  # pretend the .mov is unreadable
    converted = video_convert.ensure_readable(original_name)
    video_convert.can_read = real_can_read
    assert converted.endswith("iphone_h264.mp4") and real_can_read(converted)
    assert video_convert.ensure_readable(original_name, "always") == converted   # reuses the existing copy
    print("video conversion OK")
else:
    print("video conversion skipped (no ffmpeg; run: pip install imageio-ffmpeg)")

original_finder = video_convert.find_ffmpeg
video_convert.find_ffmpeg = lambda: None
try:
    video_convert.convert_to_mp4(os.path.join(TMP, "iphone.mov"))
    raise AssertionError("expected an error when ffmpeg is missing")
except RuntimeError as error:
    assert "imageio-ffmpeg" in str(error)
video_convert.find_ffmpeg = original_finder
print("missing-ffmpeg message OK")

# ---------- API ----------
os.environ["COMPROCTOR_DB"] = os.path.join(TMP, "test.db")
os.environ["COMPROCTOR_EVIDENCE"] = os.path.join(TMP, "evidence_api")
from fastapi.testclient import TestClient
from src.api import app

client = TestClient(app)
event = {"event_id": "a1", "timestamp": "2026-11-28T10:00:00", "camera_id": "CAM01", "track_id": 3,
         "seat_id": "R1-C1", "category": "head", "behavior": "head_left", "confidence": 0.9,
         "evidence_path": None, "video_time_s": 1.2}
assert client.post("/events", json=event).json()["ok"]
assert client.get("/events").json()[0]["category"] == "head"
assert client.patch("/events/a1/status", json={"status": "Reviewed"}).json()["ok"]
assert client.get("/events?status=Reviewed").json()[0]["status"] == "Reviewed"
assert client.patch("/events/a1/status", json={"status": "Bad"}).status_code == 400
print("api OK")

# ---------- pipeline + eval with a fake pose model ----------
import src.pipeline as pipeline_module


def fake_load_pose_model(path):
    return None


def fake_detect_people(model, frame, track=True):
    """Frame brightness decides the pose: bright frame = student 1 turns left. Student 2 sits still."""
    turned = frame[0, 0, 0] > 150
    xy1, conf1 = make_person(nose_dx=-45 if turned else 0.0)
    xy2, conf2 = make_person(shift_x=250)
    return [{"track_id": 1, "box": [80, 100, 220, 340], "xy": xy1, "conf": conf1},
            {"track_id": 2, "box": [330, 100, 470, 340], "xy": xy2, "conf": conf2}]


pipeline_module.load_pose_model = fake_load_pose_model
pipeline_module.detect_people = fake_detect_people

config = yaml.safe_load(open("configs/config.yaml"))
config["models"]["head_classifier"] = head_path
config["models"]["body_classifier"] = body_path
config["baseline"]["frames"] = 5
config["temporal"].update({"window_frames": 10, "vote_ratio": 0.8, "cooldown_frames": 30})
config["evidence"]["dir"] = os.path.join(TMP, "evidence")
config["seat_map"]["corners"] = [[0, 0], [600, 0], [600, 400], [0, 400]]

pipeline = pipeline_module.Pipeline(config)
dark, bright = np.full((400, 600, 3), 60, np.uint8), np.full((400, 600, 3), 220, np.uint8)
all_events = []
for i in range(40):
    frame = bright if i >= 15 else dark
    events, _ = pipeline.process(frame, i / 10)
    all_events += events
assert len(all_events) == 1, all_events
event = all_events[0]
assert event["behavior"] == "head_left" and event["category"] == "head" and event["track_id"] == 1
assert event["seat_id"] and os.path.exists(event["evidence_path"]) and os.path.exists(event["clip_path"])
print("pipeline OK ->", event["seat_id"], event["behavior"])

# ---------- backend client: detections -> POST /detections tracks ----------
from src.backend_client import jpeg_bytes, to_track, utc_timestamp

_, detections = pipeline.process(bright, 4.0)
assert all(d["seat_id"] for d in detections)          # seat for every student, not only alerted ones
track = to_track(detections[0], bright.shape)
assert track["bbox"] == {"x1": 80.0, "y1": 100.0, "x2": 220.0, "y2": 340.0}
assert track["head_label"] in ("head_left", "normal") and track["seat_id"] == detections[0]["seat_id"]
calibrating = to_track({"track_id": 5, "box": [-5, 10, 50, 900], "head": "calibrating",
                        "body": "calibrating"}, bright.shape)
assert calibrating["head_label"] is None and calibrating["body_label"] is None
assert calibrating["bbox"]["x1"] == 0 and calibrating["bbox"]["y2"] == 400   # clipped to the frame
typo = to_track({"track_id": 6, "box": [1, 1, 5, 5], "head": "head_righ", "body": "lean"})
assert typo["head_label"] is None and typo["body_label"] == "lean"
assert to_track({"track_id": 7, "box": [50, 50, 50, 80], "head": "normal", "body": "normal"}) is None
assert utc_timestamp().endswith("Z") and len(utc_timestamp()) == 24
assert jpeg_bytes(np.zeros((1080, 1920, 3), np.uint8))[:2] == b"\xff\xd8"
print("backend client OK")

# a full room: 36 students in one frame
def fake_detect_36(model, frame, track=True):
    people = []
    for i in range(36):
        xy, conf = make_person(shift_x=(i % 6) * 250, nose_dx=-45 if i == 7 else 0.0)
        xy[:, 1] += (i // 6) * 300
        people.append({"track_id": i + 1, "box": [0, 0, 10, 10], "xy": xy, "conf": conf})
    return people

pipeline_module.detect_people = fake_detect_36
room = pipeline_module.Pipeline(config, save_files=False)
for i in range(30):
    _, detections = room.process(dark, i / 10)
assert len(detections) == 36
assert room.frames_processed == 30 and "classify" in room.stage_report()
print("36 students OK |", room.stage_report())
pipeline_module.detect_people = fake_detect_people

# eval.py on a synthetic video (still dark for 1.5 s, then bright)
video_path = os.path.join(TMP, "test.mp4")
writer = cv2.VideoWriter(video_path, cv2.VideoWriter_fourcc(*"mp4v"), 10, (600, 400))
for i in range(60):
    writer.write(bright if i >= 15 and i < 45 else dark)
writer.release()
truth_path = os.path.join(TMP, "truth.csv")
pd.DataFrame([{"video": video_path, "behavior": "head_left", "start_s": 1.5, "end_s": 4.5},
              {"video": video_path, "behavior": "head_right", "start_s": 5.0, "end_s": 5.5}]).to_csv(truth_path, index=False)

out_dir = os.path.join(TMP, "eval_events")
sys.argv = ["eval.py", "--truth", truth_path, "--out", out_dir]
sys.modules["src.pipeline"].Pipeline.__init__.__defaults__ = (False,)  # no evidence files during eval
original_load = pipeline_module.load_classifier
pipeline_module.load_classifier = lambda path: head_clf if "head" in os.path.basename(path) else body_clf
config_path = os.path.join(TMP, "config.yaml")
yaml.safe_dump(config, open(config_path, "w"))
sys.argv += ["--config", config_path]
runpy.run_path("eval.py", run_name="__main__")
metrics = pd.read_csv(os.path.join(out_dir, "metrics.csv")).set_index("behavior")
assert metrics.loc["head_left", "tp"] == 1 and metrics.loc["head_right", "fn"] == 1
for name in ("metrics.csv", "test_results.csv", "confusion_matrix.png", "efficiency.txt"):
    assert os.path.exists(os.path.join(out_dir, name)), name
print("eval OK")
print("\nALL TESTS PASSED")
