"""POST /events accepts the exact payload model/src/pipeline.py sends."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from evidence import evidence_root
from pipeline_events import event_time_utc

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100


def loren_event(**over):
    """Same keys and value types as Pipeline._make_event in model/."""
    event = {
        "event_id": str(uuid.uuid4()),
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "video_time_s": 12.5,
        "camera_id": "CAM01",
        "track_id": 3,
        "seat_id": None,
        "category": "head",
        "behavior": "head_left",
        "confidence": 0.873,
        "evidence_path": None,
        "clip_path": None,
    }
    event.update(over)
    return event


@pytest.fixture()
def running(client):
    s = client.post("/sessions/start", json={"session_name": "Quiz"}).json()
    return {"client": client, "s": s["id"]}


@pytest.fixture()
def pipeline_dir(tmp_path, monkeypatch):
    d = tmp_path / "model_evidence"
    d.mkdir()
    monkeypatch.setenv("COMPROCTOR_PIPELINE_EVIDENCE_DIR", str(d))
    return d


def post(c, **over):
    return c.post("/events", json=loren_event(**over))


def test_creates_incident_camera_and_track(running):
    c = running["client"]
    r = post(c)
    assert r.status_code == 200, r.text
    ack = r.json()
    assert ack["action"] == "created" and ack["session_id"] == running["s"]

    cams = c.get("/cameras").json()
    assert [cam["camera_name"] for cam in cams] == ["CAM01"]
    assert cams[0]["status"] == "online"

    inc = c.get(f"/incidents/{ack['incident_id']}").json()
    assert inc["behavior_type"] == "head_left"
    assert inc["camera_name"] == "CAM01"
    assert inc["track_id"] == 3
    assert inc["review_status"] == "Pending"
    assert inc["seat_id"] is None  # this camera has no seat map
    assert "confidence" not in inc  # dropped on purpose

    counts = c.get(f"/sessions/{running['s']}/counts").json()
    assert counts[0]["total_tracks_seen"] == 1


def test_seat_id_is_stored_and_confidence_is_ignored(running):
    c = running["client"]
    ack = post(c, seat_id="R3-C4", confidence=0.99).json()
    inc = c.get(f"/incidents/{ack['incident_id']}").json()
    assert inc["seat_id"] == "R3-C4"
    assert "confidence" not in inc
    row = c.get("/incidents/export").text.splitlines()
    assert "Seat ID" in row[0] and "R3-C4" in row[1]


def test_seat_is_filled_in_when_a_later_alert_has_it(running):
    c = running["client"]
    t0 = datetime.now() - timedelta(minutes=5)
    a = post(c, timestamp=t0.isoformat(timespec="seconds")).json()
    b = post(c, timestamp=(t0 + timedelta(seconds=5)).isoformat(timespec="seconds"),
             seat_id="R1-C2").json()
    assert b["incident_id"] == a["incident_id"]
    assert c.get(f"/incidents/{a['incident_id']}").json()["seat_id"] == "R1-C2"


def test_same_seat_on_two_cameras_stays_two_incidents(running):
    c = running["client"]
    a = post(c, camera_id="CAM01", seat_id="R2-C2").json()
    b = post(c, camera_id="CAM02", seat_id="R2-C2").json()
    assert a["incident_id"] != b["incident_id"]


def test_same_event_twice_is_one_incident(running):
    c = running["client"]
    event = loren_event()
    first = c.post("/events", json=event).json()
    second = c.post("/events", json=event).json()
    assert second["action"] == "duplicate"
    assert second["incident_id"] == first["incident_id"]
    assert len(c.get("/incidents").json()) == 1


def test_repeat_within_cooldown_extends_then_new_after(running):
    c = running["client"]
    t0 = datetime.now() - timedelta(minutes=5)
    a = post(c, timestamp=t0.isoformat(timespec="seconds")).json()
    b = post(c, timestamp=(t0 + timedelta(seconds=10)).isoformat(timespec="seconds")).json()
    assert b["action"] == "extended" and b["incident_id"] == a["incident_id"]

    inc = c.get(f"/incidents/{a['incident_id']}").json()
    assert inc["end_ts"] != inc["start_ts"]

    later = post(c, timestamp=(t0 + timedelta(seconds=90)).isoformat(timespec="seconds")).json()
    assert later["action"] == "created" and later["incident_id"] != a["incident_id"]


def test_other_behavior_track_or_camera_is_separate(running):
    c = running["client"]
    ids = {
        post(c).json()["incident_id"],
        post(c, behavior="lean", category="body").json()["incident_id"],
        post(c, track_id=4).json()["incident_id"],
        post(c, camera_id="CAM02").json()["incident_id"],
    }
    assert len(ids) == 4
    names = sorted(cam["camera_name"] for cam in c.get("/cameras").json())
    assert names == ["CAM01", "CAM02"]


def test_rejected_without_running_session(client):
    r = post(client)
    assert r.status_code == 409
    assert "No monitoring session" in r.json()["detail"]


@pytest.mark.parametrize("bad", [
    {"behavior": "normal"}, {"behavior": "cheating"},
    {"camera_id": "  "}, {"track_id": -1}, {"timestamp": "yesterday"},
    {"seat_id": "R3 C4; drop"}, {"seat_id": "x" * 21},
])
def test_validation(running, bad):
    assert post(running["client"], **bad).status_code == 422


def test_needs_pipeline_key(raw_client, prof_headers):
    raw_client.headers.clear()
    assert raw_client.post("/events", json=loren_event()).status_code == 401
    assert raw_client.post("/events", json=loren_event(),
                           headers=prof_headers).status_code == 403


# ---------- timestamps ----------

def test_naive_timestamp_is_this_pcs_local_time():
    naive = datetime(2026, 12, 18, 14, 3, 7)
    assert event_time_utc(naive) == naive.astimezone().astimezone(timezone.utc)


def test_timestamp_with_offset_is_respected():
    manila = datetime(2026, 12, 18, 14, 0, tzinfo=timezone(timedelta(hours=8)))
    assert event_time_utc(manila) == datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)


# ---------- evidence ----------

def test_evidence_jpeg_is_copied_into_protected_storage(running, pipeline_dir):
    c = running["client"]
    (pipeline_dir / "20261218_140307_000001_id3_head_left.jpg").write_bytes(JPEG)
    windows_style = "evidence\\20261218_140307_000001_id3_head_left.jpg"
    ack = post(c, evidence_path=windows_style).json()
    assert ack["has_evidence"] is True

    img = c.get(f"/incidents/{ack['incident_id']}/evidence")
    assert img.status_code == 200 and img.content == JPEG
    inc = c.get(f"/incidents/{ack['incident_id']}").json()
    assert (evidence_root() / inc["evidence_path"]).is_file()
    # the pipeline's own file is left alone
    assert (pipeline_dir / "20261218_140307_000001_id3_head_left.jpg").exists()


def test_missing_or_bad_evidence_still_saves_the_incident(running, pipeline_dir):
    c = running["client"]
    (pipeline_dir / "fake.jpg").write_bytes(b"not a jpeg")
    paths = ("evidence/missing.jpg", "evidence/fake.jpg", "evidence/clip.mp4")
    for track_id, path in enumerate(paths, start=10):
        ack = post(c, evidence_path=path, track_id=track_id).json()
        assert ack["action"] == "created" and ack["has_evidence"] is False


def test_evidence_path_cannot_reach_other_files(running, pipeline_dir, tmp_path):
    c = running["client"]
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(JPEG)  # outside the pipeline's evidence folder
    paths = ("../secret.jpg", str(secret), "..\\..\\secret.jpg")
    for track_id, path in enumerate(paths, start=20):
        ack = post(c, evidence_path=path, track_id=track_id).json()
        assert ack["has_evidence"] is False


def test_extension_adds_evidence_if_first_alert_had_none(running, pipeline_dir):
    c = running["client"]
    t0 = datetime.now() - timedelta(minutes=5)
    a = post(c, timestamp=t0.isoformat(timespec="seconds")).json()
    assert a["has_evidence"] is False
    (pipeline_dir / "later.jpg").write_bytes(JPEG)
    b = post(c, timestamp=(t0 + timedelta(seconds=5)).isoformat(timespec="seconds"),
             evidence_path="evidence/later.jpg").json()
    assert b["action"] == "extended" and b["has_evidence"] is True


# ---------- real-time ----------

def test_app_gets_camera_and_incident_messages(running, prof_headers):
    c = running["client"]
    token = prof_headers["Authorization"].split(" ", 1)[1]
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        ws.receive_json()  # ping
        post(c)
        first, second = ws.receive_json(), ws.receive_json()
        assert first["type"] == "camera.status"
        assert second["type"] == "incident.created"
        assert second["data"]["behavior_type"] == "head_left"
