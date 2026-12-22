"""R3: the pipeline's "score" key, and R5: last_frame_at on cameras."""
import time
from datetime import datetime

import pytest

from conftest import iso, person, send
from models import Track


def cameras(client):
    return {c["camera_name"]: c for c in client.get("/cameras").json()}


def stored_confidence(client, track_id):
    with client.db_factory() as db:
        return db.query(Track).filter(Track.track_id == track_id).one().last_person_confidence


# ---------- R3: "score" is the YOLO person confidence ----------

def track(track_id, **extra):
    t = {"track_id": track_id, "bbox": {"x1": 10, "y1": 10, "x2": 100, "y2": 200}}
    t.update(extra)
    return t


def test_score_is_stored_as_person_confidence(setup):
    assert send(setup, setup["a"], [track(1, score=0.83)]).status_code == 201
    assert stored_confidence(setup["client"], 1) == pytest.approx(0.83)


def test_person_confidence_still_works(setup):
    assert send(setup, setup["a"], [track(1, person_confidence=0.7)]).status_code == 201
    assert stored_confidence(setup["client"], 1) == pytest.approx(0.7)


@pytest.mark.parametrize("bad", [1.5, -0.1, "high"])
def test_score_is_validated_like_person_confidence(setup, bad):
    assert send(setup, setup["a"], [track(1, score=bad)]).status_code == 422


def test_score_is_never_in_incidents(setup):
    send(setup, setup["a"], [track(1, score=0.9)])
    c = setup["client"]
    c.post("/incidents", json={"session_id": setup["s"], "camera_id": setup["a"],
                               "track_id": 1, "behavior_type": "repeated_head_turning",
                               "start_ts": iso(5)})
    incident = c.get("/incidents").json()[0]
    assert not {"score", "person_confidence", "behavior_score",
                "confidence"} & set(incident)


# ---------- R5: last_frame_at ----------

def test_new_camera_has_no_frame_time(setup):
    assert cameras(setup["client"])["Camera A"]["last_frame_at"] is None


def test_last_frame_at_moves_with_every_batch(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    first = cameras(c)["Camera A"]["last_frame_at"]
    assert first is not None and first.endswith("Z")
    time.sleep(0.01)
    send(setup, setup["a"], [])   # an empty batch is still a frame
    second = cameras(c)["Camera A"]["last_frame_at"]
    assert datetime.fromisoformat(second) > datetime.fromisoformat(first)
    assert cameras(c)["Camera B"]["last_frame_at"] is None   # per camera


def test_status_reports_do_not_move_last_frame_at(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    before = cameras(c)["Camera A"]["last_frame_at"]
    time.sleep(0.01)
    c.put(f"/cameras/{setup['a']}/status", json={"status": "offline"})
    c.put(f"/cameras/{setup['a']}/status", json={"status": "online"})
    after = cameras(c)["Camera A"]
    assert after["last_frame_at"] == before
    assert after["status"] == "online"


def test_last_frame_at_is_in_the_websocket_camera_message(setup, prof_headers):
    c = setup["client"]
    token = prof_headers["Authorization"].split()[1]
    c.put(f"/cameras/{setup['a']}/status", json={"status": "offline"})
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        assert ws.receive_json()["type"] == "ping"
        send(setup, setup["a"], [person(1)])    # offline -> online
        msg = ws.receive_json()
    assert msg["type"] == "camera.status"
    assert msg["data"]["last_frame_at"] is not None
