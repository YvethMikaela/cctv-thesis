"""
Reference client for the AI pipeline (Member 1) -> ComProctor backend.

This file is an EXAMPLE for Loren to copy into model/src/ (for instance as
model/src/backend_client.py). The backend does not import it. It needs only
`requests`, `numpy` and `opencv-python`, which model/ already uses.

What it does, per docs/CHECKLIST_LOREN.md:
  - sends the X-API-Key header on every request
  - registers this camera once and reuses its numeric id
  - follows the running monitoring session (GET /sessions/active)
  - sends the head and body classifier labels as they are (no conversion),
    and works with Pipeline.process()'s detections without any change
  - sends POST /detections about 5 times per second, even with no people
    (that is the camera's heartbeat for the watchdog)
  - uploads the evidence JPEG for every incident the server reports "created"
  - never blocks the video loop: one background thread does all the HTTP

Usage inside run.py (sketch):

    client = BackendClient("http://localhost:8000",
                           os.environ["COMPROCTOR_PIPELINE_KEY"],
                           camera_name=config["camera"]["id"])
    client.start()
    for frame, timestamp in read_frames(source):
        events, detections = pipeline.process(frame, timestamp)
        client.submit(frame, detections)
    client.stop()
"""
import queue
import threading
import time
from datetime import datetime, timezone

import cv2
import requests

# Labels the backend accepts from each classifier (API_CONTRACT.md section 6).
HEAD_LABELS = {"head_left", "head_right", "head_behind", "head_forward_peek", "normal"}
BODY_LABELS = {"lean", "arm_extended", "normal"}

_warned = set()


def clean_label(label, allowed):
    """The label if the backend accepts it, otherwise None.

    "calibrating" becomes None (no reliable data, never suspicious). An
    unknown label (for example a typo that got into the training data) also
    becomes None instead of making the backend reject the whole batch; it is
    printed once so it can be fixed.
    """
    if label in allowed:
        return label
    if label not in (None, "calibrating") and label not in _warned:
        _warned.add(label)
        print(f"[backend] unknown label {label!r} sent as null; check the classifier")
    return None


def to_track(detection):
    """One entry of Pipeline.process()'s `detections` -> one /detections track.

    Sends the head and body classifier labels separately, so a student who
    turns while leaning counts for both rules. Uses "seat_id" and "score"
    (YOLO person confidence) when the detection has them; both are optional.
    Returns None for a box the backend would reject.
    """
    x1, y1, x2, y2 = [max(0.0, float(v)) for v in detection["box"]]
    if x2 <= x1 or y2 <= y1:
        return None
    track = {
        "track_id": int(detection["track_id"]),
        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
        "head_label": clean_label(detection.get("head"), HEAD_LABELS),
        "body_label": clean_label(detection.get("body"), BODY_LABELS),
        "seat_id": detection.get("seat_id"),
    }
    score = detection.get("score")
    if score is not None:
        track["person_confidence"] = min(1.0, max(0.0, float(score)))
    return track


def jpeg_bytes(frame, box=None, max_width=1280, quality=85):
    """Encode the evidence frame small enough for the 2 MB limit."""
    image = frame.copy()
    if box is not None:
        x1, y1, x2, y2 = [int(v) for v in box]
        cv2.rectangle(image, (x1, y1), (x2, y2), (0, 0, 255), 3)
    height, width = image.shape[:2]
    if width > max_width:
        scale = max_width / width
        image = cv2.resize(image, (max_width, int(height * scale)))
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("could not encode evidence JPEG")
    return buffer.tobytes()


class BackendClient:
    def __init__(self, base_url, api_key, camera_name, send_hz=5.0,
                 session_check_seconds=2.0, timeout=3.0):
        self.base = base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers["X-API-Key"] = api_key
        self.camera_name = camera_name
        self.send_every = 1.0 / send_hz
        self.session_check_seconds = session_check_seconds
        self.timeout = timeout

        self.camera_id = None
        self.session_id = None
        self._last_session_check = 0.0
        self._last_submit = 0.0
        # Only the newest frames matter: when the network is slow, old
        # batches are dropped instead of piling up.
        self._queue = queue.Queue(maxsize=10)
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._running = False

    # ---- called from the video loop (never blocks) ----------------------
    def start(self):
        self._running = True
        self._thread.start()

    def stop(self):
        self._running = False
        self._queue.put(None)
        self._thread.join(timeout=5)

    def submit(self, frame, detections):
        """Call once per processed frame; it keeps about send_hz per second."""
        now = time.monotonic()
        if now - self._last_submit < self.send_every:
            return
        self._last_submit = now
        item = (datetime.now(timezone.utc), frame.copy(), list(detections))
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            try:
                self._queue.get_nowait()  # drop the oldest
            except queue.Empty:
                pass
            self._queue.put_nowait(item)

    # ---- background thread ----------------------------------------------
    def _worker(self):
        while self._running:
            item = self._queue.get()
            if item is None:
                break
            try:
                self._send(*item)
            except requests.RequestException as error:
                print(f"[backend] network error: {error}")
            except Exception as error:  # keep the thread alive no matter what
                print(f"[backend] error: {error}")

    def _ensure_camera(self):
        if self.camera_id is not None:
            return
        reply = self.http.post(f"{self.base}/cameras",
                               json={"camera_name": self.camera_name, "status": "online"},
                               timeout=self.timeout)
        if reply.status_code == 409:  # already registered: reuse its id
            reply = self.http.get(f"{self.base}/cameras", timeout=self.timeout)
            reply.raise_for_status()
            for camera in reply.json():
                if camera["camera_name"] == self.camera_name:
                    self.camera_id = camera["id"]
                    return
            raise RuntimeError(f"camera {self.camera_name!r} not found after 409")
        self._check(reply)
        self.camera_id = reply.json()["id"]

    def _refresh_session(self):
        now = time.monotonic()
        if now - self._last_session_check < self.session_check_seconds:
            return
        self._last_session_check = now
        reply = self.http.get(f"{self.base}/sessions/active", timeout=self.timeout)
        if reply.status_code == 404:
            self.session_id = None  # no exam running: send nothing
            return
        self._check(reply)
        self.session_id = reply.json()["id"]

    def _send(self, frame_ts, frame, detections):
        self._ensure_camera()
        self._refresh_session()
        if self.session_id is None:
            return

        tracks = [t for t in (to_track(d) for d in detections) if t is not None]
        reply = self.http.post(f"{self.base}/detections", json={
            "session_id": self.session_id,
            "camera_id": self.camera_id,
            "frame_ts": frame_ts.isoformat().replace("+00:00", "Z"),
            "tracks": tracks,  # [] is fine: it is the heartbeat
        }, timeout=self.timeout)
        if reply.status_code == 409:  # session was stopped meanwhile
            self.session_id = None
            self._last_session_check = 0.0
            return
        self._check(reply)

        boxes = {d["track_id"]: d["box"] for d in detections}
        for incident in reply.json().get("incidents", []):
            print(f"[backend] {incident['action'].upper()} incident #{incident['incident_id']} "
                  f"{incident['behavior_type']} (track {incident['track_id']})")
            if incident["action"] == "created":
                image = jpeg_bytes(frame, boxes.get(incident["track_id"]))
                upload = self.http.post(
                    f"{self.base}/incidents/{incident['incident_id']}/evidence",
                    files={"file": ("evidence.jpg", image, "image/jpeg")},
                    timeout=self.timeout)
                self._check(upload)

    @staticmethod
    def _check(reply):
        if reply.status_code == 401:
            raise RuntimeError("401: wrong or missing COMPROCTOR_PIPELINE_KEY")
        if reply.status_code >= 400:
            raise RuntimeError(f"{reply.status_code} {reply.request.method} "
                               f"{reply.url}: {reply.text[:200]}")
