"""Pretend to be Loren's AI pipeline.

Sends fake per-frame detections (with pose labels) to /detections, runs the
Week 6 rules and the Week 7 Event Manager, and talks to /incidents:
  - first rule hit            -> POST /incidents        (new incident)
  - more hits within cooldown -> PUT  /incidents/{id}/extend
  - hit after the cooldown    -> POST /incidents        (new incident)

Usage (server must be running):
    python simulate_pipeline.py
    python simulate_pipeline.py http://127.0.0.1:8000
"""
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

client = httpx.Client(base_url=BASE, timeout=10)


def get_or_create_camera(name: str) -> int:
    r = client.post("/cameras", json={"camera_name": name})
    if r.status_code == 201:
        return r.json()["id"]
    cams = client.get("/cameras").json()
    return next(c["id"] for c in cams if c["camera_name"] == name)


def get_or_start_session() -> int:
    r = client.post("/sessions/start", json={"session_name": "Simulation"})
    if r.status_code == 201:
        return r.json()["id"]
    sessions = client.get("/sessions").json()
    return next(s["id"] for s in sessions if s["status"] == "running")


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
                    print(f"CREATE  {d.behavior_type} -> {r.status_code}",
                          r.json().get("id", r.json()))
                elif d.action == "extend":
                    r = client.put(f"/incidents/{d.incident_id}/extend",
                                   json={"end_ts": iso(d.end_ts)})
                    print(f"EXTEND  incident {d.incident_id} -> {r.status_code}")
                else:
                    print(f"IGNORE  {d.reason}")
            t += 1 / FPS

    print("\nIncidents:")
    for i in client.get("/incidents", params={"session_id": session_id}).json():
        print(f"  #{i['id']} {i['behavior_type']} {i['start_ts']} -> "
              f"{i['end_ts']} [{i['review_status']}]")


if __name__ == "__main__":
    main()
