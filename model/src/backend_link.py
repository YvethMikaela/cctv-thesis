"""Connects the AI pipeline to the ComProctor backend (backend/ folder).

There is ONE backend: the FastAPI app in backend/main.py. This module is the
pipeline's side of that connection.

    camera thread (one per camera)              sender thread (one in total)
    -------------------------------              ----------------------------
    Pipeline.process(frame) -> per-frame labels
    CameraLink.observe():
      - behavior rules (backend/behavior_rules.py)
      - event manager  (backend/event_manager.py)
      - saves evidence image + clip
      - queues HTTP jobs  ───────────────────>  POST /detections
                                                POST /incidents
                                                POST /incidents/{id}/evidence
                                                PUT  /incidents/{id}/extend
                                                PUT  /cameras/{id}/status

Every request carries the X-API-Key header (the backend's PIPELINE_API_KEY).
The monitoring session is started by the professor in the mobile app; the
pipeline only waits for it.

The behavior rules and the event manager are imported from backend/ so the
pipeline and the backend always use the same thresholds and incident logic
(they are the same code that backend/simulate_pipeline.py uses).

HTTP calls run on the sender thread, so a slow or offline backend never slows
the video loop. If the backend is down, detection batches are dropped (the
counts are only "live" anyway). The evidence image is uploaded to the backend,
which keeps it in its own protected evidence folder; the clip of the seconds
before the alert stays on the pipeline computer (model/evidence/).
"""
import os
import queue
import sys
import threading
import time
from datetime import datetime, timezone

import cv2
import httpx

_BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from behavior_rules import BehaviorAnalyzer  # noqa: E402  (backend/behavior_rules.py)
from event_manager import EventManager  # noqa: E402  (backend/event_manager.py)

# Must match HeadLabel / BodyLabel in backend/schemas.py. Anything else
# (e.g. "calibrating") is sent as None = not reliable, never suspicious.
HEAD_LABELS = {"head_left", "head_right", "head_behind", "head_forward_peek", "normal"}
BODY_LABELS = {"arm_extended", "lean", "normal"}
MAX_EVIDENCE_BYTES = 5 * 1024 * 1024  # backend limit per image


def iso(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).isoformat()


def clean_label(label, allowed):
    return label if label in allowed else None


def clean_box(box):
    """[x1, y1, x2, y2] as the backend expects it, or None if not usable."""
    x1, y1, x2, y2 = (max(0.0, float(v)) for v in box)
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2, y2]


def encode_jpeg(image, max_bytes=MAX_EVIDENCE_BYTES):
    """JPEG bytes under the backend's size limit (lower quality if needed)."""
    for quality in (90, 75, 60, 45):
        ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if ok and len(data) <= max_bytes:
            return data.tobytes()
    return None


class BackendClient:
    """Shared by all cameras: knows the running session and sends HTTP jobs in order."""

    def __init__(self, url, api_key=None, http=None, queue_size=500,
                 session_refresh_seconds=3.0):
        if http is None:
            if not api_key:
                raise ValueError("The backend needs the pipeline API key "
                                 "(set PIPELINE_API_KEY, see model/README.md).")
            http = httpx.Client(base_url=url.rstrip("/"), timeout=5,
                                headers={"X-API-Key": api_key})
        self.http = http
        self.session_refresh_seconds = session_refresh_seconds
        self.session_id = None
        self._last_refresh = 0.0
        self._jobs = queue.Queue(maxsize=queue_size)
        self._dropped = 0
        self._last_warning = 0.0
        self._thread = None
        self._stop = threading.Event()

    # ---------- setup ----------

    def register_camera(self, name):
        """Return the backend's integer camera id for this camera name."""
        response = self.http.post("/cameras", json={"camera_name": name})
        if response.status_code == 201:
            return response.json()["id"]
        if response.status_code != 409:  # 409 = already registered
            response.raise_for_status()
        cameras = self.http.get("/cameras").json()
        return next(c["id"] for c in cameras if c["camera_name"] == name)

    def refresh_session(self):
        """Find the running monitoring session (started from the mobile app)."""
        self._last_refresh = time.monotonic()
        try:
            response = self.http.get("/sessions")
            if response.status_code in (401, 403):
                self._warn("backend refused the pipeline API key (check PIPELINE_API_KEY)")
                return self.session_id
            response.raise_for_status()
            running = [s["id"] for s in response.json() if s["status"] == "running"]
        except httpx.HTTPError as error:
            self._warn(f"backend not reachable: {error}")
            return self.session_id
        new_id = running[-1] if running else None
        if new_id != self.session_id:
            print(f"[backend] monitoring session: {new_id or 'none running (waiting)'}")
        self.session_id = new_id
        return new_id

    # ---------- job queue ----------

    def submit(self, job, droppable=False):
        try:
            if droppable:
                self._jobs.put_nowait(job)
            else:
                self._jobs.put(job, timeout=1)
        except queue.Full:
            self._dropped += 1
            self._warn(f"backend too slow, dropped {self._dropped} job(s)")

    def start(self):
        self._thread = threading.Thread(target=self._run, name="backend-sender", daemon=True)
        self._thread.start()

    def close(self, timeout=5.0):
        """Send what is still queued (up to `timeout` seconds), then stop."""
        if self._thread:
            deadline = time.monotonic() + timeout
            while not self._jobs.empty() and time.monotonic() < deadline:
                time.sleep(0.05)
            self._stop.set()
            self._thread.join(timeout=1)

    def _run(self):
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=0.2)
            except queue.Empty:
                if time.monotonic() - self._last_refresh > self.session_refresh_seconds:
                    self.refresh_session()
                continue
            self.run_job(job)

    def run_job(self, job):
        """Execute one job. Public so tests can run jobs without the thread."""
        kind = job[0]
        try:
            if kind == "detections":
                response = self.http.post("/detections", json=job[1])
                if response.status_code == 409:  # session stopped from the app
                    self.refresh_session()
            elif kind == "create":
                _, payload, link, image = job
                response = self.http.post("/incidents", json=payload)
                incident_id = None
                if response.status_code == 201:
                    incident_id = response.json()["id"]
                    print(f"[incident #{incident_id}] {link.camera_name} track {payload['track_id']}: "
                          f"{payload['behavior_type']} (possible risk, pending review)")
                elif response.status_code == 409:
                    detail = response.json().get("detail")
                    if isinstance(detail, dict):
                        incident_id = detail.get("existing_incident_id")
                if response.status_code == 201 and image is not None:
                    upload = self.http.post(
                        f"/incidents/{incident_id}/evidence",
                        files={"file": ("evidence.jpg", image, "image/jpeg")})
                    if upload.status_code >= 400:
                        self._warn(f"evidence not uploaded ({upload.status_code}): {upload.text[:200]}")
                if incident_id is not None:
                    link.manager.record_incident_id(
                        payload["session_id"], payload["camera_id"], payload["track_id"],
                        payload["behavior_type"], incident_id)
                elif response.status_code >= 400:
                    self._warn(f"incident not saved ({response.status_code}): {response.text[:200]}")
            elif kind == "extend":
                _, incident_id, end_ts = job
                self.http.put(f"/incidents/{incident_id}/extend", json={"end_ts": end_ts})
            elif kind == "status":
                _, camera_id, status = job
                self.http.put(f"/cameras/{camera_id}/status", json={"status": status})
        except httpx.HTTPError as error:
            self._warn(f"backend not reachable: {error}")

    def _warn(self, message, every_seconds=5.0):
        now = time.monotonic()
        if now - self._last_warning >= every_seconds:
            print(f"[warning] {message}")
            self._last_warning = now


class CameraLink:
    """The backend side of ONE camera: behavior rules, event manager, evidence.

    Track IDs are per camera. Track 3 on Camera A and track 3 on Camera B are
    different people as far as the system knows (no cross-camera matching).
    """

    def __init__(self, client, camera_name, evidence_dir, detections_interval=0.5,
                 save_clips=True):
        self.client = client
        self.camera_name = camera_name
        self.camera_id = client.register_camera(camera_name)
        self.evidence_dir = evidence_dir
        self.detections_interval = detections_interval
        self.save_clips = save_clips
        # Head labels and body labels are separate streams, so each gets its
        # own analyzer: head_* labels -> repeated_head_turning,
        # lean -> sustained_lateral_leaning.
        self.head_rules = BehaviorAnalyzer()
        self.body_rules = BehaviorAnalyzer()
        self.manager = EventManager(capture_evidence=self._capture_evidence)
        self._images = {}  # evidence_path -> JPEG bytes waiting for upload
        self._last_sent = None
        self._frame = None
        self._boxes = {}
        self._clip_buffer = None

    def set_status(self, status):
        self.client.submit(("status", self.camera_id, status))

    def observe(self, frame, detections, epoch_ts, clip_buffer=None):
        """Call once per processed frame with Pipeline.process() detections.
        Returns the event-manager decisions (create / extend / ignore)."""
        session_id = self.client.session_id
        if session_id is None:
            return []  # no monitoring session running: nothing is recorded

        self._frame, self._clip_buffer = frame, clip_buffer
        self._boxes = {d["track_id"]: d["box"] for d in detections}

        decisions = []
        for d in detections:
            if d["head"] == "calibrating":
                continue
            for rules, label in ((self.head_rules, d["head"]), (self.body_rules, d["body"])):
                for event in rules.observe(session_id, self.camera_id, d["track_id"], epoch_ts, label):
                    decisions.append(self.manager.handle(session_id, self.camera_id, d["track_id"], event))

        creates = [x for x in decisions if x.action == "create"]
        due = self._last_sent is None or epoch_ts - self._last_sent >= self.detections_interval
        if due or creates:  # an incident needs its track registered first
            self._send_detections(session_id, detections, epoch_ts)

        for decision in decisions:
            if decision.action == "create":
                self.client.submit(("create", {
                    "session_id": decision.session_id,
                    "camera_id": decision.camera_id,
                    "track_id": decision.track_id,
                    "behavior_type": decision.behavior_type,
                    "start_ts": iso(decision.start_ts),
                    "end_ts": iso(decision.end_ts),
                    "evidence_path": decision.evidence_path,
                }, self, self._images.pop(decision.evidence_path, None)))
            elif decision.action == "extend":
                self.client.submit(("extend", decision.incident_id, iso(decision.end_ts)))
        return decisions

    def _send_detections(self, session_id, detections, epoch_ts):
        tracks = []
        for d in detections:
            box = clean_box(d["box"])
            if box is None:
                continue
            tracks.append({
                "track_id": int(d["track_id"]),
                "box": box,
                "person_confidence": float(min(1.0, max(0.0, d.get("person_conf", 1.0)))),
                "head": clean_label(d["head"], HEAD_LABELS),
                "body": clean_label(d["body"], BODY_LABELS),
            })
        self.client.submit(("detections", {
            "session_id": session_id,
            "camera_id": self.camera_id,
            "timestamp": iso(epoch_ts),
            "tracks": tracks[:200],  # backend limit per frame
        }), droppable=True)
        self._last_sent = epoch_ts

    def _capture_evidence(self, session_id, camera_id, track_id, event, relative_path):
        """Called by the event manager for every NEW incident. Prepares the
        frame with the person boxed (uploaded to the backend with the
        incident) and saves the seconds before it as a clip on this computer."""
        if self._frame is None:
            return
        image = self._frame.copy()
        box = self._boxes.get(track_id)
        if box is not None:
            x1, y1, x2, y2 = [int(v) for v in box]
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 0, 255), 3)
            cv2.putText(image, f"{self.camera_name} ID {track_id}: possible {event.behavior_type}",
                        (x1, max(y1 - 10, 20)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        self._images[relative_path] = encode_jpeg(image)
        if self.save_clips and self._clip_buffer is not None:
            clip_path = os.path.join(self.evidence_dir, os.path.splitext(relative_path)[0] + ".mp4")
            os.makedirs(os.path.dirname(clip_path), exist_ok=True)
            self._clip_buffer.save_to(clip_path)
