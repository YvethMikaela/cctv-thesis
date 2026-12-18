"""
Sends the pipeline's per-frame detections to the backend (backend/), which runs the
temporal rules (repeated_head_turning, sustained_lateral_leaning) and the camera watchdog.

Usage (see run.py):

    client = BackendClient(base_url, camera_name="CAM01")
    client.start()                                  # registers the camera, follows the session
    for frame, timestamp in read_frames(source, on_lost=client.report_offline):
        events, detections = pipeline.process(frame, timestamp)
        client.submit(frame, detections)            # never blocks, limits itself to ~5 per second
    client.close()

What it does:
- POST /cameras once (409 -> look the id up in GET /cameras).
- GET /sessions/active every ~2 s; 404 = no exam running -> nothing is sent.
- POST /detections about 5 times per second, also with "tracks": [] (heartbeat).
- For every incident the rules "created", uploads the frame with that student boxed
  to POST /incidents/{id}/evidence.
- PUT /cameras/{id}/status offline when the video source is lost.

All HTTP runs in background threads. When the network is slow, old batches are
dropped instead of queued, so the server always gets the newest frame.
"""
import threading
import time
from datetime import datetime, timezone

import cv2
import requests

from src.events import auth_headers, warn_if_error

HEAD_LABELS = {"head_left", "head_right", "head_behind", "head_forward_peek", "normal"}
BODY_LABELS = {"lean", "arm_extended", "normal"}

MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
_warned_labels = set()


def utc_timestamp():
    """e.g. 2026-12-18T06:03:07.250Z"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_label(label, allowed):
    """Label as the backend accepts it: a known label, or None (calibrating / unknown)."""
    if label in allowed:
        return label
    if label != "calibrating" and label not in _warned_labels:
        _warned_labels.add(label)
        print(f"[warning] unknown label {label!r} sent as null (fix data/labels.csv and retrain)")
    return None


def to_bbox(box, frame_shape=None):
    """[x1, y1, x2, y2] -> {"x1", "y1", "x2", "y2"} clipped to the frame, or None if empty."""
    x1, y1, x2, y2 = [float(v) for v in box]
    x1, y1 = max(x1, 0.0), max(y1, 0.0)
    if frame_shape is not None:
        height, width = frame_shape[:2]
        x2, y2 = min(x2, float(width)), min(y2, float(height))
    if x2 <= x1 or y2 <= y1:
        return None
    return {"x1": round(x1, 1), "y1": round(y1, 1), "x2": round(x2, 1), "y2": round(y2, 1)}


def to_track(detection, frame_shape=None):
    """One entry of Pipeline.process()'s detections -> one track of POST /detections."""
    bbox = to_bbox(detection["box"], frame_shape)
    if bbox is None:
        return None
    track = {
        "track_id": int(detection["track_id"]),
        "bbox": bbox,
        "head_label": clean_label(detection["head"], HEAD_LABELS),
        "body_label": clean_label(detection["body"], BODY_LABELS),
        "seat_id": detection.get("seat_id"),
    }
    if detection.get("score") is not None:
        track["score"] = round(float(detection["score"]), 3)
    return track


def jpeg_bytes(image, max_width=1280, quality=85):
    """Encode as JPEG, at most max_width wide and under the backend's 2 MB limit."""
    height, width = image.shape[:2]
    if width > max_width:
        image = cv2.resize(image, (max_width, int(height * max_width / width)))
    while True:
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            raise RuntimeError("could not encode JPEG")
        if len(encoded) <= MAX_EVIDENCE_BYTES or quality <= 40:
            return encoded.tobytes()
        quality -= 15


def draw_evidence(frame, bbox, track_id, behavior):
    image = frame.copy()
    x1, y1, x2, y2 = (int(bbox[k]) for k in ("x1", "y1", "x2", "y2"))
    cv2.rectangle(image, (x1, y1), (x2, y2), (0, 0, 255), 3)
    cv2.putText(image, f"ID {track_id}: {behavior}", (x1, max(y1 - 10, 20)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
    return image


class BackendClient:
    def __init__(self, base_url, camera_name, batches_per_second=5.0, session_poll_seconds=2.0):
        self.base = base_url.rstrip("/")
        self.camera_name = camera_name
        self.min_interval = 1.0 / batches_per_second
        self.session_poll_seconds = session_poll_seconds

        self.camera_id = None
        self.session_id = None
        self._last_submit = 0.0
        self._offline_reported = False

        self._pending = None              # newest batch waiting for the worker (older ones are dropped)
        self._wakeup = threading.Condition()
        self._stopping = False
        self._stop_event = threading.Event()
        self._threads = []

    # ---------- public ----------
    def start(self):
        for target in (self._follow_session, self._send_batches):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def submit(self, frame, detections):
        """Call once per processed frame. Cheap when skipped; never waits for the network."""
        now = time.monotonic()
        if now - self._last_submit < self.min_interval:
            return
        if self.camera_id is None or self.session_id is None:
            return                        # not registered yet, or no exam running
        self._last_submit = now

        tracks = [t for t in (to_track(d, frame.shape) for d in detections) if t is not None]
        batch = {"session_id": self.session_id, "camera_id": self.camera_id,
                 "frame_ts": utc_timestamp(), "tracks": tracks}
        # Copy: run.py draws on the frame for the preview window after this call.
        with self._wakeup:
            self._pending = (batch, frame.copy())
            self._wakeup.notify()

    def report_offline(self):
        """The video source was lost. The next accepted batch marks the camera online again."""
        if self.camera_id is None or self._offline_reported:
            return
        self._offline_reported = True
        threading.Thread(target=self._put_status, args=("offline",), daemon=True).start()

    def close(self, timeout=3.0):
        with self._wakeup:
            self._stopping = True
            self._wakeup.notify_all()
        self._stop_event.set()
        for thread in self._threads:
            thread.join(timeout)

    # ---------- background threads ----------
    def _follow_session(self):
        while not self._stop_event.is_set():
            try:
                if self.camera_id is None:
                    self.camera_id = self._register_camera()
                self._poll_session()
            except requests.RequestException as error:
                print(f"[warning] backend not reachable: {error}")
            self._stop_event.wait(self.session_poll_seconds)

    def _send_batches(self):
        while True:
            with self._wakeup:
                while self._pending is None and not self._stopping:
                    self._wakeup.wait()
                if self._pending is None:
                    return
                batch, frame = self._pending
                self._pending = None
            try:
                self._post_batch(batch, frame)
            except requests.RequestException as error:
                print(f"[warning] could not send detections: {error}")

    # ---------- HTTP ----------
    def _register_camera(self):
        reply = requests.post(f"{self.base}/cameras", headers=auth_headers(), timeout=3,
                              json={"camera_name": self.camera_name, "status": "online"})
        if reply.status_code == 409:
            reply = requests.get(f"{self.base}/cameras", headers=auth_headers(), timeout=3)
            warn_if_error(reply, "GET /cameras")
            reply.raise_for_status()
            cameras = reply.json()
            if isinstance(cameras, dict):     # tolerate {"items": [...]} style replies
                cameras = cameras.get("items") or cameras.get("cameras") or []
            for camera in cameras:
                if camera.get("camera_name") == self.camera_name:
                    print(f"[backend] camera {self.camera_name} already registered, id {camera['id']}")
                    return camera["id"]
            print(f"[warning] camera {self.camera_name} gave 409 but is not in GET /cameras")
            return None
        warn_if_error(reply, "POST /cameras")
        reply.raise_for_status()
        camera_id = reply.json()["id"]
        print(f"[backend] camera {self.camera_name} registered, id {camera_id}")
        return camera_id

    def _poll_session(self):
        reply = requests.get(f"{self.base}/sessions/active", headers=auth_headers(), timeout=3)
        if reply.status_code == 404:
            session_id = None
        else:
            warn_if_error(reply, "GET /sessions/active")
            reply.raise_for_status()
            session_id = reply.json()["id"]
        if session_id != self.session_id:
            print(f"[backend] active session: {session_id if session_id is not None else 'none'}")
        self.session_id = session_id

    def _post_batch(self, batch, frame):
        reply = requests.post(f"{self.base}/detections", json=batch, headers=auth_headers(), timeout=3)
        if reply.status_code == 409:      # the professor just stopped the session
            if self.session_id == batch["session_id"]:
                self.session_id = None
            print("[backend] session stopped")
            return
        warn_if_error(reply, "POST /detections")
        if reply.status_code >= 400:
            return
        self._offline_reported = False

        boxes = {t["track_id"]: t["bbox"] for t in batch["tracks"]}
        for incident in reply.json().get("incidents", []):
            if incident.get("action") != "created":
                continue                  # "extended" needs no new evidence
            print(f"[INCIDENT] #{incident['incident_id']} ID {incident['track_id']} "
                  f"-> {incident['behavior_type']}")
            bbox = boxes.get(incident["track_id"])
            image = draw_evidence(frame, bbox, incident["track_id"], incident["behavior_type"]) \
                if bbox else frame
            self._upload_evidence(incident["incident_id"], jpeg_bytes(image))

    def _upload_evidence(self, incident_id, data):
        reply = requests.post(f"{self.base}/incidents/{incident_id}/evidence",
                              files={"file": ("evidence.jpg", data, "image/jpeg")},
                              headers=auth_headers(), timeout=5)
        warn_if_error(reply, f"evidence for incident {incident_id}")

    def _put_status(self, status):
        try:
            reply = requests.put(f"{self.base}/cameras/{self.camera_id}/status",
                                 json={"status": status}, headers=auth_headers(), timeout=3)
            warn_if_error(reply, f"PUT camera status {status}")
        except requests.RequestException as error:
            print(f"[warning] could not report camera {status}: {error}")
