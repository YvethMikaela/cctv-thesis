"""Pretend to be Loren's AI pipeline.

Sends fake per-frame detections (with pose labels) to /detections, runs the
Week 6 rules and the Week 7 Event Manager, and talks to /incidents:
  - first rule hit            -> POST /incidents        (new incident)
  - more hits within cooldown -> PUT  /incidents/{id}/extend
  - hit after the cooldown    -> POST /incidents        (new incident)
  - each new incident         -> POST /incidents/{id}/evidence (placeholder image)

The pipeline authenticates with the X-API-Key secret (read from
app_secrets.json / PIPELINE_API_KEY on this computer). Starting a session is
a professor action, so if no session is running pass --user to log in:

    python simulate_pipeline.py --user prof_santos
    python simulate_pipeline.py http://127.0.0.1:8000 --user prof_santos

Usage (server must be running):
    python simulate_pipeline.py
"""
import argparse
import base64
import sys
from datetime import datetime, timedelta, timezone
from getpass import getpass

import httpx

from behavior_rules import BehaviorAnalyzer
from config import settings
from event_manager import EventManager

# Placeholder for the annotated frame the real pipeline would save.
EVIDENCE_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABQODxIPDRQSEBIXFRQYHjIhHhwcHj0sLiQySUBMS0dA"
    "RkVQWnNiUFVtVkVGZIhlbXd7gYKBTmCNl4x9lnN+gXz/2wBDARUXFx4aHjshITt8U0ZTfHx8fHx8"
    "fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHz/wAARCAC0AUADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDmKKKK"
    "oAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
    "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKfFE88gjjG5z0Gc"
    "Um7asTaSuxlFXP7LvP8Anj/48P8AGj+y7z/nj/48P8aj2tP+ZfeZ+2pfzL7ynRVz+y7z/nj/AOPD"
    "/Gj+y7z/AJ4/+PD/ABo9rT/mX3h7al/MvvKdFXP7LvP+eP8A48P8aP7LvP8Anj/48P8AGj2tP+Zf"
    "eHtqX8y+8p0Vc/su8/54/wDjw/xo/su8/wCeP/jw/wAaPa0/5l94e2pfzL7ynRVz+y7z/nj/AOPD"
    "/Gj+y7z/AJ4/+PD/ABo9rT/mX3h7al/MvvKdFXP7LvP+eP8A48P8aP7LvP8Anj/48P8AGj2tP+Zf"
    "eHtqX8y+8p0VLPby2zhJl2sRnGQeKiq001dGiaaugooopjCiiigAooooAKKKKACiiigAooooAKKK"
    "KACiiigAooooAKKKKACiiigAooooAKuaT/yEYvx/kap1c0n/AJCMX4/yNZ1f4cvRmVb+FL0Yl1dX"
    "C3UyrPKAHYABzxzUX2u5/wCfiX/vs0Xn/H5P/wBdG/nUNEIR5VoEIR5VoTfa7n/n4l/77NH2u5/5"
    "+Jf++zUNFVyR7FckexN9ruf+fiX/AL7NH2u5/wCfiX/vs1DRRyR7ByR7E32u5/5+Jf8Avs0fa7n/"
    "AJ+Jf++zUNFHJHsHJHsTfa7n/n4l/wC+zR9ruf8An4l/77NQ0UckewckexN9ruf+fiX/AL7NH2u5"
    "/wCfiX/vs1DRRyR7ByR7Glrn/H4n/XMfzNZtaWuf8fif9cx/M1m1nh/4UTLDfwYhRRRWx0BRRRQA"
    "UUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFXNJ/5CMX4/yNU6uaT/AMhG"
    "L8f5Gs6v8OXozKt/Cl6MhvP+Pyf/AK6N/OoamvP+Pyf/AK6N/OoaqHwoqHwoKKKKosKKKKACiiig"
    "AooooAKKKKANLXP+PxP+uY/maza0tc/4/E/65j+ZrNrHD/wonPhv4MQooorY6AooooAKKKKACiii"
    "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACrmk/wDIRi/H+RqnVzSf+QjF+P8AI1nV"
    "/hy9GZVv4UvRkN5/x+T/APXRv51DU15/x+T/APXRv51DVQ+FFQ+FBRRRVFhRRRQAUUUUAFFFFABR"
    "RRQBpa5/x+J/1zH8zWbWlrn/AB+J/wBcx/M1m1jh/wCFE58N/BiFFFFbHQFFFFABRRRQAUUUUAFF"
    "FFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAVc0n/kIxfj/ACNU6uaT/wAhGL8f5Gs6v8OX"
    "ozKt/Cl6MhvP+Pyf/ro386hqa8/4/J/+ujfzqGqh8KKh8KCiiiqLCiiigAooooAKKKKACiiigDS1"
    "z/j8T/rmP5ms2tLXP+PxP+uY/mazaxw/8KJz4b+DEKKKK2OgKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAq5pP/ACEYvx/kap1c0n/kIxfj/I1nV/hy9GZVv4UvRkN5"
    "/wAfk/8A10b+dQ1Nef8AH5P/ANdG/nUNVD4UVD4UFFFFUWFFFFABRRRQAUUUUAFFFFAGlrn/AB+J"
    "/wBcx/M1m1pa5/x+J/1zH8zWbWOH/hROfDfwYhRRRWx0BRRRQAUUUUAFFFFABRRRQAUUUUAFFFFA"
    "BRRRQAUUUUAFFFFABRRRQAUUUUAFXNJ/5CMX4/yNU6uaT/yEYvx/kazq/wAOXozKt/Cl6MhvP+Py"
    "f/ro386hqa8/4/J/+ujfzqGqh8KKh8KCiiiqLCiiigAooooAKKKKACiiigDS1z/j8T/rmP5ms2tL"
    "XP8Aj8T/AK5j+ZrNrHD/AMKJz4b+DEKKKK2OgKKKKACiiigAooooAKKKKACiiigAooooAKKKKACi"
    "iigAooooAKKKKACiiigAq5pP/IRi/H+RqnVzSf8AkIxfj/I1nV/hy9GZVv4UvRkN5/x+T/8AXRv5"
    "1DU15/x+T/8AXRv51DVQ+FFQ+FBRRRVFhRRRQAUUUUAFFFFABRRRQBpa5/x+J/1zH8zWbWlrn/H4"
    "n/XMfzNZtY4f+FE58N/BiFFFFbHQFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUA"
    "FFFFABRRRQAVc0n/AJCMX4/yNU6uaT/yEYvx/kazq/w5ejMq38KXoyG8/wCPyf8A66N/Ooa0bnTb"
    "uS5ldYsqzkg7h0z9ai/su8/54/8Ajw/xqY1afKveX3kQrU+Ve8vvKdFXP7LvP+eP/jw/xo/su8/5"
    "4/8Ajw/xqva0/wCZfeX7al/MvvKdFXP7LvP+eP8A48P8aP7LvP8Anj/48P8AGj2tP+ZfeHtqX8y+"
    "8p0Vc/su8/54/wDjw/xo/su8/wCeP/jw/wAaPa0/5l94e2pfzL7ynRVz+y7z/nj/AOPD/Gj+y7z/"
    "AJ4/+PD/ABo9rT/mX3h7al/MvvKdFXP7LvP+eP8A48P8aP7LvP8Anj/48P8AGj2tP+ZfeHtqX8y+"
    "8m1z/j8T/rmP5ms2tLXP+PxP+uY/mazanD/wokYb+DEKKKK2OgKKKKACiiigAooooAKKKKACiiig"
    "AooooAKKKKACiiigAooooAKKKKACiiigApyO0bBkYqw6EHBptFAib7Xc/wDPxL/32aPtdz/z8S/9"
    "9moaKnkj2J5I9ib7Xc/8/Ev/AH2aPtdz/wA/Ev8A32ahoo5I9g5I9ib7Xc/8/Ev/AH2aPtdz/wA/"
    "Ev8A32ahoo5I9g5I9ib7Xc/8/Ev/AH2aPtdz/wA/Ev8A32ahoo5I9g5I9ib7Xc/8/Ev/AH2aPtdz"
    "/wA/Ev8A32ahoo5I9g5I9ib7Xc/8/Ev/AH2aPtdz/wA/Ev8A32ahoo5I9g5I9h0kjytukdnPTLHN"
    "NooqrWKStsFFFFAwooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACi"
    "iigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooA//Z"
)

parser = argparse.ArgumentParser()
parser.add_argument("base", nargs="?", default="http://127.0.0.1:8000")
parser.add_argument("--user", help="professor username (only needed to start a session)")
args = parser.parse_args()
BASE = args.base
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

client = httpx.Client(
    base_url=BASE, timeout=10,
    headers={"X-API-Key": settings.pipeline_api_key},
)


def get_or_create_camera(name: str) -> int:
    r = client.post("/cameras", json={"camera_name": name})
    if r.status_code == 201:
        return r.json()["id"]
    cams = client.get("/cameras").json()
    return next(c["id"] for c in cams if c["camera_name"] == name)


def get_or_start_session() -> int:
    sessions = client.get("/sessions")
    sessions.raise_for_status()
    running = [s for s in sessions.json() if s["status"] == "running"]
    if running:
        return running[0]["id"]

    if not args.user:
        sys.exit("No session is running. Start one in /docs (login first), "
                 "or run again with --user <professor username>.")
    login = httpx.post(
        f"{BASE}/auth/login",
        data={"username": args.user, "password": getpass("Professor password: ")},
    )
    if login.status_code != 200:
        sys.exit(f"Login failed: {login.json().get('detail')}")
    r = httpx.post(
        f"{BASE}/sessions/start", json={"session_name": "Simulation"},
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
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
                "timestamp": iso(t),
                "tracks": [{
                    "track_id": TRACK_ID,
                    "box": [100, 50, 220, 300],
                    "person_confidence": 0.9,
                    # Same as Loren's pipeline: one head label + one body label
                    "head": label if label.startswith("head_") else "normal",
                    "body": label if label in ("lean", "arm_extended") else "normal",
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
                        incident_id = r.json()["id"]
                        manager.record_incident_id(
                            session_id, camera_id, TRACK_ID,
                            d.behavior_type, incident_id,
                        )
                        up = client.post(
                            f"/incidents/{incident_id}/evidence",
                            files={"file": ("evidence.jpg", EVIDENCE_JPEG, "image/jpeg")},
                        )
                        print(f"  evidence upload -> {up.status_code}")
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
