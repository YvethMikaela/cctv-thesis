"""End-to-end: Loren's pipeline output -> model/src/backend_link.py -> this API.

Uses the same in-memory database as the other API tests. Pipeline.process()
detections are faked (no camera or YOLO needed); everything after that is
the real code the live pipeline runs.
"""
import os
import sys
import time

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

MODEL_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "model"))
sys.path.insert(0, MODEL_DIR)
from src.backend_link import BackendClient, CameraLink, clean_box, clean_label, HEAD_LABELS  # noqa: E402

FPS = 10
FRAME = np.zeros((240, 320, 3), np.uint8)


def drain(backend):
    """Run queued HTTP jobs now, in order (the live app uses a thread)."""
    while not backend._jobs.empty():
        backend.run_job(backend._jobs.get_nowait())


def det(track_id, head="normal", body="normal", box=(10, 10, 100, 200)):
    return {"track_id": track_id, "box": list(box), "person_conf": 0.88,
            "head": head, "body": body}


def play(link, script, t0, track_id=1):
    """script: [(head, body, seconds), ...] -> feeds frames at FPS. Returns end time."""
    t = t0
    for head, body, seconds in script:
        for _ in range(int(seconds * FPS)):
            link.observe(FRAME, [det(track_id, head, body)], t)
            drain(link.client)
            t += 1 / FPS
    return t


TURNS = [("head_left", "normal", 1.5), ("normal", "normal", 2),
         ("head_right", "normal", 1.5), ("normal", "normal", 2),
         ("head_left", "normal", 1.5), ("normal", "normal", 2)]


@pytest.fixture()
def links(client, pipeline_only, tmp_path):
    # The pipeline only has the X-API-Key, exactly like the live run.
    # The professor (client) starts the session, as the mobile app would.
    backend = BackendClient("http://test", http=pipeline_only)
    session = client.post("/sessions/start", json={"session_name": "Quiz 1"}).json()
    backend.refresh_session()
    assert backend.session_id == session["id"]
    a = CameraLink(backend, "Camera A", str(tmp_path), save_clips=False)
    b = CameraLink(backend, "Camera B", str(tmp_path), save_clips=False)
    return {"client": client, "backend": backend, "a": a, "b": b,
            "s": session["id"], "evidence": tmp_path}


def test_cameras_are_registered_once_by_name(links):
    again = CameraLink(links["backend"], "Camera A", str(links["evidence"]))
    assert again.camera_id == links["a"].camera_id
    names = [c["camera_name"] for c in links["client"].get("/cameras").json()]
    assert names == ["Camera A", "Camera B"]


def test_repeated_head_turning_creates_one_incident_with_evidence(links):
    c, a = links["client"], links["a"]
    t0 = time.time() - 60
    t = play(a, [("normal", "normal", 2)] + TURNS, t0)
    incidents = c.get("/incidents", params={"session_id": links["s"]}).json()
    assert len(incidents) == 1
    inc = incidents[0]
    assert inc["behavior_type"] == "repeated_head_turning"
    assert inc["camera_name"] == "Camera A" and inc["track_id"] == 1
    assert inc["review_status"] == "Pending"
    assert inc["evidence_available"] is True
    image = c.get(f"/incidents/{inc['id']}/evidence")
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"

    # More turning soon after -> same incident is extended, not duplicated.
    play(a, TURNS, t)
    incidents = c.get("/incidents", params={"session_id": links["s"]}).json()
    assert len(incidents) == 1
    assert incidents[0]["end_ts"] > inc["end_ts"]


def test_sustained_lean_comes_from_the_body_label(links):
    c, b = links["client"], links["b"]
    play(b, [("normal", "normal", 1), ("normal", "lean", 6)], time.time() - 30, track_id=4)
    incidents = c.get("/incidents").json()
    assert [(i["behavior_type"], i["camera_name"], i["track_id"]) for i in incidents] == [
        ("sustained_lateral_leaning", "Camera B", 4)]


def test_same_track_id_on_two_cameras_is_not_merged(links):
    c = links["client"]
    t0 = time.time() - 10
    for i in range(10):
        links["a"].observe(FRAME, [det(1), det(2, box=(150, 10, 250, 200))], t0 + i / FPS)
        links["b"].observe(FRAME, [det(1)], t0 + i / FPS)
        drain(links["backend"])
    counts = {r["camera_name"]: r["total_tracks_seen"]
              for r in c.get(f"/sessions/{links['s']}/counts").json()}
    assert counts == {"Camera A": 2, "Camera B": 1}


def test_calibrating_people_are_counted_but_never_flagged(links):
    c, a = links["client"], links["a"]
    t0 = time.time() - 30
    for i in range(10 * FPS):
        a.observe(FRAME, [det(7, "calibrating", "calibrating")], t0 + i / FPS)
        drain(links["backend"])
    assert c.get("/incidents").json() == []
    count = c.get(f"/sessions/{links['s']}/cameras/{a.camera_id}/counts").json()
    assert count["total_tracks_seen"] == 1


def test_nothing_is_recorded_without_a_running_session(links):
    c, a = links["client"], links["a"]
    c.post(f"/sessions/{links['s']}/stop")
    links["backend"].refresh_session()
    assert links["backend"].session_id is None
    play(a, [("normal", "normal", 2)] + TURNS, time.time() - 60)
    assert c.get("/incidents").json() == []


def test_detections_are_throttled(links):
    a, backend = links["a"], links["backend"]
    t0 = time.time() - 10
    sent = 0
    for i in range(20):  # 2 seconds at 10 FPS, interval 0.5 s -> 4 batches
        a.observe(FRAME, [det(1)], t0 + i / FPS)
        sent += backend._jobs.qsize()
        drain(backend)
    assert sent == 4


def test_head_and_body_are_sent_separately(links):
    a, backend = links["a"], links["backend"]
    a.observe(FRAME, [det(1, "head_left", "lean"), det(2, "calibrating", "calibrating")], time.time())
    kind, payload = backend._jobs.get_nowait()[:2]
    assert kind == "detections" and "timestamp" in payload
    tracks = {t["track_id"]: t for t in payload["tracks"]}
    assert tracks[1]["head"] == "head_left" and tracks[1]["body"] == "lean"
    assert tracks[1]["box"] == [10.0, 10.0, 100.0, 200.0]
    assert tracks[2]["head"] is None and tracks[2]["body"] is None
    backend.run_job((kind, payload))  # the backend accepts this payload


def test_pipeline_needs_the_api_key():
    with pytest.raises(ValueError):
        BackendClient("http://localhost:8000", api_key=None)


def test_label_and_box_cleaning():
    assert clean_label("head_left", HEAD_LABELS) == "head_left"
    assert clean_label("calibrating", HEAD_LABELS) is None
    assert clean_box([-5, 10, 100, 200]) == [0.0, 10.0, 100.0, 200.0]
    assert clean_box([50, 10, 40, 200]) is None
