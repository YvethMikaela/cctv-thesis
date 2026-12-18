"""Pretend to be Loren's AI pipeline.

Sends fake per-frame detections (pose label + seat) to /detections. The
SERVER runs the behavior rules and creates or extends incidents; each reply
lists them. For every newly created incident this script uploads a fake
evidence JPEG, as the real pipeline would upload the alert frame:
  - 3 head turns              -> incident created   (repeated_head_turning)
  - 3 more turns soon after   -> same incident extended
  - 3 turns after a long calm -> a second incident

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

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FPS = 10
TRACK_ID = 1
SEAT_ID = "R2-C3"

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
                    "seat_id": SEAT_ID,
                }],
            }
            r = client.post("/detections", json=frame)
            r.raise_for_status()
            for hit in r.json()["incidents"]:
                print(f"{hit['action'].upper():8} incident #{hit['incident_id']} "
                      f"{hit['behavior_type']} (track {hit['track_id']})")
                if hit["action"] == "created":
                    client.post(
                        f"/incidents/{hit['incident_id']}/evidence",
                        files={"file": ("evidence.jpg", FAKE_JPEG,
                                        "image/jpeg")},
                    ).raise_for_status()
            t += 1 / FPS

    print("\nDone. Open the app (or /docs with a professor token) to see "
          f"the incidents of session {session_id}.")


if __name__ == "__main__":
    main()
