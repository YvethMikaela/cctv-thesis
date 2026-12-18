"""Behavior rules running inside the server on POST /detections."""
from datetime import datetime, timedelta, timezone

import pytest

from behavior_rules import rule_config_from_env
from conftest import person
from rule_engine import engine as rule_engine

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 50
T0 = datetime.now(timezone.utc) - timedelta(minutes=10)


class Stream:
    """Plays per-frame pose labels for one camera, like the pipeline would."""

    def __init__(self, ctx, camera, hz=5):
        self.ctx, self.camera, self.hz = ctx, camera, hz
        self.t = 0.0
        self.incidents = []

    def frame(self, labels, at=None):
        """labels: {track_id: (pose_label, seat_id)}"""
        ts = T0 + timedelta(seconds=self.t if at is None else at)
        tracks = []
        for track_id, (label, seat) in labels.items():
            p = person(track_id)
            p["pose_label"] = label
            if seat:
                p["seat_id"] = seat
            tracks.append(p)
        r = self.ctx["client"].post("/detections", json={
            "session_id": self.ctx["s"], "camera_id": self.camera,
            "frame_ts": ts.isoformat(), "tracks": tracks,
        })
        assert r.status_code == 201, r.text
        self.incidents += r.json()["incidents"]
        return r.json()

    def hold(self, seconds, label, track=1, seat=None):
        for _ in range(int(seconds * self.hz)):
            self.frame({track: (label, seat)})
            self.t += 1 / self.hz

    def turns(self, n, track=1, seat=None, hold=1.5, rest=2.0):
        for i in range(n):
            self.hold(hold, "head_left" if i % 2 == 0 else "head_right",
                      track, seat)
            self.hold(rest, "normal", track, seat)


def incidents(ctx):
    return ctx["client"].get("/incidents").json()


# ---------- repeated head turning ----------

def test_three_turns_make_one_incident_with_seat(setup):
    s = Stream(setup, setup["a"])
    s.turns(3, seat="R2-C5")
    assert [i["action"] for i in s.incidents] == ["created"]
    inc = incidents(setup)
    assert len(inc) == 1
    assert inc[0]["behavior_type"] == "repeated_head_turning"
    assert inc[0]["seat_id"] == "R2-C5"
    assert inc[0]["track_id"] == 1 and inc[0]["review_status"] == "Pending"
    assert inc[0]["start_ts"] < inc[0]["end_ts"]


def test_one_or_two_turns_and_glances_are_not_incidents(setup):
    s = Stream(setup, setup["a"])
    s.turns(2)
    s.hold(30, "normal")
    for _ in range(5):          # quick glances (0.4 s) never count
        s.hold(0.4, "head_left")
        s.hold(2, "normal")
    assert incidents(setup) == []


def test_more_turns_within_cooldown_extend_the_same_incident(setup):
    s = Stream(setup, setup["a"])
    s.turns(6)
    assert [i["action"] for i in s.incidents] == ["created", "extended"]
    assert len(incidents(setup)) == 1


def test_turns_after_cooldown_make_a_new_incident(setup):
    s = Stream(setup, setup["a"])
    s.turns(3)
    s.hold(70, "normal")
    s.turns(3)
    assert [i["action"] for i in s.incidents] == ["created", "created"]
    assert len(incidents(setup)) == 2


# ---------- sustained leaning ----------

def test_sustained_lean_is_an_incident_but_short_lean_is_not(setup):
    s = Stream(setup, setup["a"])
    s.hold(3, "lean")
    s.hold(2, "normal")
    assert incidents(setup) == []
    s.hold(6, "lean", seat="R1-C1")
    inc = incidents(setup)
    assert [i["behavior_type"] for i in inc] == ["sustained_lateral_leaning"]
    assert inc[0]["seat_id"] == "R1-C1"


# ---------- separation and robustness ----------

def test_same_track_id_on_two_cameras_is_never_combined(setup):
    a, b = Stream(setup, setup["a"]), Stream(setup, setup["b"])
    # two turns seen by camera A, one by camera B: no camera has three
    a.turns(2)
    b.turns(1)
    assert incidents(setup) == []


def test_unreliable_labels_never_make_incidents(setup):
    s = Stream(setup, setup["a"])
    s.hold(60, None)
    assert incidents(setup) == []


def test_late_frames_are_skipped(setup):
    s = Stream(setup, setup["a"])
    s.hold(2, "normal")
    # a stale frame from the past must not break or fake anything
    r = s.frame({1: ("head_left", None)}, at=-100)
    assert r["incidents"] == []
    s.turns(3)
    assert len(incidents(setup)) == 1


def test_stopping_the_session_clears_rule_state(setup):
    c = setup["client"]
    s = Stream(setup, setup["a"])
    s.turns(2)
    c.post(f"/sessions/{setup['s']}/stop")
    new = c.post("/sessions/start", json={"session_name": "Quiz 2"}).json()
    s.ctx = {**setup, "s": new["id"]}
    s.turns(1)  # only 1 turn in the new session: no incident
    assert incidents(setup) == []


def test_pipeline_uploads_evidence_for_the_returned_incident(setup):
    c = setup["client"]
    s = Stream(setup, setup["a"])
    s.turns(3)
    incident_id = s.incidents[0]["incident_id"]
    r = c.post(f"/incidents/{incident_id}/evidence",
               files={"file": ("e.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 200 and r.json()["has_evidence"] is True


def test_app_is_notified_over_websocket(setup, prof_headers):
    c = setup["client"]
    token = prof_headers["Authorization"].split(" ", 1)[1]
    s = Stream(setup, setup["a"])
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        ws.receive_json()  # ping
        s.turns(3)
        types = []
        while "incident.created" not in types:
            types.append(ws.receive_json()["type"])
    assert types[-1] == "incident.created"


# ---------- send rate and thresholds ----------

def test_under_two_frames_per_second_is_too_slow_for_default_rules(setup):
    """With a 0.5 s gap tolerance, frames more than 0.5 s apart (here 0.56 s,
    e.g. 2 per second plus a little delay) break every turn."""
    s = Stream(setup, setup["a"], hz=1.8)
    s.turns(3, hold=2.5)
    assert incidents(setup) == []


def test_slow_rate_works_with_a_larger_gap_tolerance(setup, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_RULE_GAP_TOLERANCE_SECONDS", "1.0")
    rule_engine.reset()
    s = Stream(setup, setup["a"], hz=1.8)
    s.turns(3, hold=2.5)
    assert len(incidents(setup)) == 1


def test_thresholds_from_environment_and_get_rules(setup, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_RULE_TURN_REPETITIONS", "2")
    monkeypatch.setenv("COMPROCTOR_RULE_MIN_LEAN_SECONDS", "8")
    rule_engine.reset()
    rules = setup["client"].get("/rules").json()
    assert rules["turn_repetitions"] == 2
    assert rules["min_lean_seconds"] == 8.0
    assert rules["incident_cooldown_seconds"] == 30.0
    assert rules["turn_labels"] == ["head_behind", "head_left", "head_right"]
    s = Stream(setup, setup["a"])
    s.turns(2)
    assert len(incidents(setup)) == 1


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_bad_threshold_settings_are_rejected(monkeypatch, value):
    monkeypatch.setenv("COMPROCTOR_RULE_TURN_REPETITIONS", value)
    with pytest.raises(ValueError):
        rule_config_from_env()


def test_get_rules_needs_credentials(raw_client):
    raw_client.headers.clear()
    assert raw_client.get("/rules").status_code == 401


# ---------- head_label + body_label (the pipeline's two classifiers) ----------

def post_split(ctx, t, head, body, track=1, seat=None, conf=True):
    track_json = {"track_id": track,
                  "bbox": {"x1": 10, "y1": 10, "x2": 100, "y2": 200},
                  "head_label": head, "body_label": body}
    if conf:
        track_json["person_confidence"] = 0.9
    if seat:
        track_json["seat_id"] = seat
    return ctx["client"].post("/detections", json={
        "session_id": ctx["s"], "camera_id": ctx["a"],
        "frame_ts": (T0 + timedelta(seconds=t)).isoformat(),
        "tracks": [track_json],
    })


def test_head_and_body_labels_both_feed_the_rules(setup):
    """A student who turns while leaning gets both incidents."""
    t, found = 0.0, []
    for i in range(3):
        for head, secs in (("head_left" if i % 2 == 0 else "head_right", 1.5),
                           ("normal", 2.0)):
            for _ in range(int(secs * 5)):
                r = post_split(setup, t, head, "lean", seat="R1-C2")
                assert r.status_code == 201, r.text
                found += r.json()["incidents"]
                t += 0.2
    kinds = sorted(i["behavior_type"] for i in found if i["action"] == "created")
    assert kinds == ["repeated_head_turning", "sustained_lateral_leaning"]
    assert {i["seat_id"] for i in incidents(setup)} == {"R1-C2"}


def test_person_confidence_is_optional(setup):
    r = post_split(setup, 0, "normal", "normal", conf=False)
    assert r.status_code == 201, r.text
    assert r.json()["received"] == 1


def test_null_head_and_body_labels_are_accepted_and_never_suspicious(setup):
    for i in range(60):
        r = post_split(setup, i * 0.2, None, None)
        assert r.status_code == 201, r.text
    assert incidents(setup) == []


def test_pose_label_and_split_labels_together_are_rejected(setup):
    p = person(1)
    p.update({"pose_label": "lean", "body_label": "lean"})
    r = setup["client"].post("/detections", json={
        "session_id": setup["s"], "camera_id": setup["a"],
        "frame_ts": T0.isoformat(), "tracks": [p]})
    assert r.status_code == 422


@pytest.mark.parametrize("field,value", [
    ("head_label", "lean"), ("body_label", "head_left"), ("head_label", "cheating"),
])
def test_labels_must_belong_to_their_classifier(setup, field, value):
    p = person(1)
    p[field] = value
    r = setup["client"].post("/detections", json={
        "session_id": setup["s"], "camera_id": setup["a"],
        "frame_ts": T0.isoformat(), "tracks": [p]})
    assert r.status_code == 422
