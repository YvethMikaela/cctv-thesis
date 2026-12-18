"""One place that runs the whole AI chain on a frame. run.py and eval.py both use it."""
import time
import uuid
from datetime import datetime, timezone

from src.classifier import load_classifier, predict_batch
from src.evidence import ClipBuffer, save_evidence
from src.features import Baseline, extract_features, shoulder_midpoint_if_visible
from src.pose import detect_people, load_pose_model
from src.seatmap import SeatMapper
from src.temporal import EventFilter


class Pipeline:
    def __init__(self, config, save_files=True):
        self.config = config
        self.save_files = save_files
        self.camera_id = config["camera"]["id"]
        self.min_conf = config["pose"]["min_keypoint_conf"]
        self.baseline_frames = config["baseline"]["frames"]
        self.min_confidence = config.get("classifier", {}).get("min_confidence", 0.0)

        self.pose_model = load_pose_model(config["models"]["pose"])
        self.head_classifier = load_classifier(config["models"]["head_classifier"])
        self.body_classifier = load_classifier(config["models"]["body_classifier"])
        self.seat_mapper = SeatMapper.from_config(config)

        evidence = config["evidence"]
        self.evidence_dir = evidence["dir"]
        self.save_clips = evidence["save_clips"]
        self.clip_buffer = ClipBuffer(evidence["clip_seconds"], evidence["clip_fps"])

        temporal = config["temporal"]
        make_filter = lambda: EventFilter(temporal["window_frames"], temporal["vote_ratio"],
                                          temporal["cooldown_frames"])
        self.head_filter = make_filter()
        self.body_filter = make_filter()
        self.baselines = {}

        # Time spent per stage, to see where a slow frame goes
        self.stage_totals = {"pose": 0.0, "features": 0.0, "classify": 0.0, "events": 0.0}
        self.frames_processed = 0

    def reset(self):
        """Call between videos so baselines and cooldowns do not carry over."""
        self.baselines = {}
        self.head_filter.reset()
        self.body_filter.reset()
        self.clip_buffer.clear()

    def process(self, frame, timestamp):
        """Return (events, detections) for one frame."""
        events, detections = [], []
        self.clip_buffer.add(frame)

        # 1. Pose model: all students in one pass
        t0 = time.perf_counter()
        people = detect_people(self.pose_model, frame, track=True)
        t1 = time.perf_counter()

        # 2. Features for every student
        # Where everyone sits, so each student can be compared with the neighbors.
        midpoints = {}
        for person in people:
            midpoint = shoulder_midpoint_if_visible(person["xy"], person["conf"], self.min_conf)
            if midpoint is not None:
                midpoints[person["track_id"]] = midpoint

        ready = []  # (person, features) for students whose calibration is done
        for person in people:
            track_id = person["track_id"]
            baseline = self.baselines.setdefault(track_id, Baseline(self.baseline_frames))
            baseline.add(person["xy"], person["conf"], self.min_conf)

            if not baseline.ready:
                detections.append({"track_id": track_id, "box": person["box"],
                                   "score": person.get("score"), "seat_id": self._seat_for(person),
                                   "head": "calibrating", "body": "calibrating"})
                continue

            others = [m for other_id, m in midpoints.items() if other_id != track_id]
            features = extract_features(person["xy"], person["conf"], baseline.values,
                                        self.min_conf, others)
            if features is not None:
                ready.append((person, features))
        t2 = time.perf_counter()

        # 3. Classifiers: ONE call per classifier for the whole room
        all_features = [features for _, features in ready]
        head_results = predict_batch(self.head_classifier, all_features)
        body_results = predict_batch(self.body_classifier, all_features)
        head_results = [(label if confidence >= self.min_confidence else "normal", confidence) for label, confidence in
                        head_results]
        body_results = [(label if confidence >= self.min_confidence else "normal", confidence) for label, confidence in
                        body_results]
        t3 = time.perf_counter()

        # 4. Majority vote, events, evidence
        for (person, _), (head_label, head_confidence), (body_label, body_confidence) in zip(
                ready, head_results, body_results):
            track_id = person["track_id"]
            # Raw per-frame labels (after min_confidence, before the majority vote):
            # the backend's temporal rules need these, not the voted alerts.
            detections.append({"track_id": track_id, "box": person["box"],
                               "score": person.get("score"), "seat_id": self._seat_for(person),
                               "head": head_label, "body": body_label})

            for category, label, confidence, event_filter in (
                ("head", head_label, head_confidence, self.head_filter),
                ("body", body_label, body_confidence, self.body_filter),
            ):
                fired = event_filter.update(track_id, label, confidence)
                if fired:
                    voted_label, mean_confidence = fired
                    events.append(self._make_event(frame, person, category,
                                                   voted_label, mean_confidence, timestamp))
        t4 = time.perf_counter()

        for name, seconds in (("pose", t1 - t0), ("features", t2 - t1),
                              ("classify", t3 - t2), ("events", t4 - t3)):
            self.stage_totals[name] += seconds
        self.frames_processed += 1
        return events, detections

    def stage_report(self):
        """Average milliseconds per frame spent in each stage."""
        if not self.frames_processed:
            return ""
        return " | ".join(f"{name} {total / self.frames_processed * 1000:.0f} ms"
                          for name, total in self.stage_totals.items())

    def _seat_for(self, person):
        return self.seat_mapper.seat_for_box(person["box"]) if self.seat_mapper else None

    def _make_event(self, frame, person, category, behavior, confidence, timestamp):
        seat_id = self._seat_for(person)
        evidence_path, clip_path = None, None
        if self.save_files:
            evidence_path = save_evidence(frame, person["box"], person["track_id"],
                                          behavior, self.evidence_dir)
            if self.save_clips:
                clip_path = self.clip_buffer.save(self.evidence_dir, person["track_id"], behavior)

        return {
            "event_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "video_time_s": round(timestamp, 2),
            "camera_id": self.camera_id,
            "track_id": person["track_id"],
            "seat_id": seat_id,
            "category": category,
            "behavior": behavior,
            "confidence": round(confidence, 3),
            "evidence_path": evidence_path,
            "clip_path": clip_path,
        }
