"""Pretend to be Loren's AI pipeline.

Sends fake per-frame detections (with pose labels) to /detections, runs the
Week 6 rules and the Week 7 Event Manager, and talks to /incidents:
  - first rule hit            -> POST /incidents        (new incident)
  - more hits within cooldown -> PUT  /incidents/{id}/extend
  - hit after the cooldown    -> POST /incidents        (new incident)
  - after each new incident   -> POST /incidents/{id}/evidence (fake JPEG)

Usage (server must be running, with the same COMPROCTOR_PIPELINE_KEY):
    python simulate_pipeline.py
    python simulate_pipeline.py http://127.0.0.1:8000

Auth: pipeline calls send COMPROCTOR_PIPELINE_KEY as X-API-Key. If no session
is running, start one in the app, or set COMPROCTOR_SIM_USER and
COMPROCTOR_SIM_PASSWORD so this script logs in as that professor to start one.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import httpx

from behavior_rules import BehaviorAnalyzer
from event_manager import EventManager

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FPS = 10
TRACK_ID = 1

TURNS = [
    ("head_left", 1.5), ("normal", 2), ("head_right", 1.5), ("normal", 2),
    ("head_left", 1.5), ("normal", 2),
]
# group 1 -> new incident; group 2 (soon after) -> extends it;
# group 3 (after a long calm period) -> a second, separate incident.
SCRIPT = (
    [("normal", 2)] + TURNS
    + [("normal", 3)] + TURNS
    + [("normal", 40)] + TURNS
)

PIPELINE_KEY = os.getenv("COMPROCTOR_PIPELINE_KEY")
if not PIPELINE_KEY:
    sys.exit("Set COMPROCTOR_PIPELINE_KEY (same value as the server).")

client = httpx.Client(base_url=BASE, timeout=10,
                      headers={"X-API-Key": PIPELINE_KEY})

# Stand-in for a real evidence frame (just enough to pass the JPEG check)
FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def get_or_create_camera(name: str) -> int:
    r = client.post("/cameras", json={"camera_name": name})
    if r.status_code == 201:
        return r.json()["id"]
    cams = client.get("/cameras").json()
    return next(c["id"] for c in cams if c["camera_name"] == name)


def get_or_start_session() -> int:
    r = client.get("/sessions/active")
    if r.status_code == 200:
        return r.json()["id"]

    user = os.getenv("COMPROCTOR_SIM_USER")
    password = os.getenv("COMPROCTOR_SIM_PASSWORD")
    if not (user and password):
        sys.exit("No session is running. Start one in the app, or set "
                 "COMPROCTOR_SIM_USER and COMPROCTOR_SIM_PASSWORD.")
    login = httpx.post(f"{BASE}/auth/login",
                       json={"username": user, "password": password})
    login.raise_for_status()
    token = login.json()["access_token"]
    r = httpx.post(f"{BASE}/sessions/start",
                   json={"session_name": "Simulation"},
                   headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    return r.json()["id"]


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def main():
    camera_id = get_or_create_camera("Camera A")
    session_id = get_or_start_session()
    print(f"session_id={session_id}  camera_id={camera_id}")

    total = sum(sec for _, sec in SCRIPT)
    t0 = (datetime.now(timezone.utc) - timedelta(seconds=total + 1)).timestamp()
    analyzer = BehaviorAnalyzer()
    manager = EventManager()  # in the real pipeline: capture_evidence=<save image>

    t = t0
    for label, seconds in SCRIPT:
        for _ in range(int(seconds * FPS)):
            frame = {
                "session_id": session_id,
                "camera_id": camera_id,
                "frame_ts": iso(t),
                "tracks": [{
                    "track_id": TRACK_ID,
                    "bbox": {"x1": 100, "y1": 50, "x2": 220, "y2": 300},
                    "person_confidence": 0.9,
                    "pose_label": label,
                }],
            }
            client.post("/detections", json=frame).raise_for_status()

            for ev in analyzer.observe(session_id, camera_id, TRACK_ID, t, label):
                d = manager.handle(session_id, camera_id, TRACK_ID, ev)
                if d.action == "create":
                    r = client.post("/incidents", json={
                        "session_id": session_id,
                        "camera_id": camera_id,
                        "track_id": TRACK_ID,
                        "behavior_type": d.behavior_type,
                        "start_ts": iso(d.start_ts),
                        "end_ts": iso(d.end_ts),
                        "evidence_path": d.evidence_path,
                    })
                    if r.status_code == 201:
                        manager.record_incident_id(
                            session_id, camera_id, TRACK_ID,
                            d.behavior_type, r.json()["id"],
                        )
                        client.post(
                            f"/incidents/{r.json()['id']}/evidence",
                            files={"file": ("evidence.jpg", FAKE_JPEG,
                                            "image/jpeg")},
                        ).raise_for_status()
                    print(f"CREATE  {d.behavior_type} -> {r.status_code}",
                          r.json().get("id", r.json()))
                elif d.action == "extend":
                    r = client.put(f"/incidents/{d.incident_id}/extend",
                                   json={"end_ts": iso(d.end_ts)})
                    print(f"EXTEND  incident {d.incident_id} -> {r.status_code}")
                else:
                    print(f"IGNORE  {d.reason}")
            t += 1 / FPS

    print("\nDone. Open the app (or /docs with a professor token) to see "
          f"the incidents of session {session_id}.")


if __name__ == "__main__":
    main()
