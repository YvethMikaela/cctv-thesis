"""Overlapping cameras: one alert for the same seat, behavior and moment."""
import csv
import io
from datetime import timedelta

import pytest

from conftest import iso, person, send
from test_server_rules import T0

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 50


def make(ctx, camera, track, seat, start_ago=20, end_ago=15,
         behavior="repeated_head_turning"):
    send(ctx, camera, [person(track)])
    r = ctx["client"].post("/incidents", json={
        "session_id": ctx["s"], "camera_id": camera, "track_id": track,
        "seat_id": seat, "behavior_type": behavior,
        "start_ts": iso(start_ago), "end_ts": iso(end_ago)})
    assert r.status_code == 201, r.text
    return r.json()


def shown(ctx, **params):
    return ctx["client"].get("/incidents", params=params).json()


# ---------- when two records are the same alert ----------

def test_same_seat_behavior_and_moment_on_two_cameras_is_one_alert(setup):
    a = make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    assert a["merged_into"] is None
    assert b["merged_into"] == a["id"]

    alerts = shown(setup)
    assert [i["id"] for i in alerts] == [a["id"]]
    seen = alerts[0]["also_seen_by"]
    assert [(s["incident_id"], s["camera_name"], s["track_id"]) for s in seen] == \
        [(b["id"], "Camera B", 9)]
    # nothing is deleted: both records are still there
    assert {i["id"] for i in shown(setup, include_merged=True)} == {a["id"], b["id"]}
    assert setup["client"].get(f"/incidents/{b['id']}").json()["merged_into"] == a["id"]


@pytest.mark.parametrize("change", [
    {"seat": "R2-C4"},                                   # another seat
    {"seat": None},                                      # no seat: never merged
    {"behavior": "sustained_lateral_leaning"},           # another behavior
    {"start_ago": 120, "end_ago": 100},                  # far apart in time
])
def test_different_alerts_are_not_merged(setup, change):
    make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, change.get("seat", "R2-C3"),
             start_ago=change.get("start_ago", 18), end_ago=change.get("end_ago", 12),
             behavior=change.get("behavior", "repeated_head_turning"))
    assert b["merged_into"] is None
    assert len(shown(setup)) == 2


def test_two_students_on_one_camera_are_never_merged(setup):
    make(setup, setup["a"], 4, "R2-C3")
    other = make(setup, setup["a"], 5, "R2-C3", start_ago=18, end_ago=12)
    assert other["merged_into"] is None
    assert len(shown(setup)) == 2


def test_small_time_difference_within_the_window_still_merges(setup):
    a = make(setup, setup["a"], 4, "R2-C3", start_ago=40, end_ago=30)
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=25, end_ago=22)  # 5 s after
    assert b["merged_into"] == a["id"]


def test_merging_can_be_turned_off(setup, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS", "0")
    make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    assert b["merged_into"] is None
    assert setup["client"].get("/rules").json()["cross_camera_merge_seconds"] == 0


def test_rules_show_the_merge_window(setup):
    assert setup["client"].get("/rules").json()["cross_camera_merge_seconds"] == 10


def test_merged_alert_lasts_until_the_latest_camera(setup):
    a = make(setup, setup["a"], 4, "R2-C3", start_ago=20, end_ago=15)
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=8)
    assert shown(setup)[0]["end_ts"] == setup["client"].get(
        f"/incidents/{b['id']}").json()["end_ts"]
    later = iso(2)
    setup["client"].put(f"/incidents/{b['id']}/extend", json={"end_ts": later})
    primary = setup["client"].get(f"/incidents/{a['id']}").json()
    assert primary["end_ts"] == setup["client"].get(
        f"/incidents/{b['id']}").json()["end_ts"]


# ---------- one review for the whole alert ----------

def test_reviewing_the_alert_reviews_every_camera_record(setup):
    a = make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    c = setup["client"]
    c.put(f"/incidents/{a['id']}/review",
          json={"review_status": "Dismissed", "review_note": "Nag-inat lang"})
    other = c.get(f"/incidents/{b['id']}").json()
    assert other["review_status"] == "Dismissed"
    assert other["review_note"] == "Nag-inat lang"
    assert other["reviewed_at"] is not None

    c.put(f"/incidents/{b['id']}/review", json={"review_status": "Pending"})
    primary = c.get(f"/incidents/{a['id']}").json()
    assert primary["review_status"] == "Pending" and primary["reviewed_at"] is None
    assert [i["id"] for i in shown(setup, review_status="Pending")] == [a["id"]]


def test_a_late_copy_follows_an_alert_that_was_already_reviewed(setup):
    a = make(setup, setup["a"], 4, "R2-C3")
    setup["client"].put(f"/incidents/{a['id']}/review", json={"review_status": "Reviewed"})
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    assert b["merged_into"] == a["id"]
    assert b["review_status"] == "Reviewed"


# ---------- evidence, app messages, export ----------

def test_each_camera_keeps_its_own_evidence(setup):
    a = make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    c = setup["client"]
    r = c.post(f"/incidents/{b['id']}/evidence",
               files={"file": ("e.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 200
    seen = c.get(f"/incidents/{a['id']}").json()["also_seen_by"][0]
    assert seen["has_evidence"] is True
    assert c.get(f"/incidents/{b['id']}/evidence").content == JPEG


def test_app_gets_one_new_alert_then_an_update(setup, prof_headers):
    c = setup["client"]
    send(setup, setup["a"], [person(4)])
    send(setup, setup["b"], [person(9)])
    token = prof_headers["Authorization"].split()[1]
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        assert ws.receive_json()["type"] == "ping"
        a = make(setup, setup["a"], 4, "R2-C3")
        first = ws.receive_json()
        b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
        second = ws.receive_json()
        c.post(f"/incidents/{b['id']}/evidence",
               files={"file": ("e.jpg", JPEG, "image/jpeg")})
        third = ws.receive_json()
    assert first["type"] == "incident.created" and first["data"]["id"] == a["id"]
    # the second camera's copy is NOT a new alert: the app updates the first
    assert second["type"] == "incident.updated" and second["data"]["id"] == a["id"]
    assert [s["incident_id"] for s in second["data"]["also_seen_by"]] == [b["id"]]
    assert third["data"]["id"] == a["id"]
    assert third["data"]["also_seen_by"][0]["has_evidence"] is True


def test_export_keeps_every_camera_record(setup):
    a = make(setup, setup["a"], 4, "R2-C3")
    b = make(setup, setup["b"], 9, "R2-C3", start_ago=18, end_ago=12)
    rows = list(csv.DictReader(io.StringIO(setup["client"].get("/incidents/export").text)))
    by_id = {int(r["Incident ID"]): r for r in rows}
    assert by_id[a["id"]]["Merged Into"] == ""
    assert by_id[b["id"]]["Merged Into"] == str(a["id"])


# ---------- the AI pipeline's two routes ----------

def test_server_rules_on_two_cameras_make_one_alert(setup):
    """Both cameras see the same student turn three times."""
    c = setup["client"]
    t, results = 0.0, []
    labels = [("head_left", 1.5), ("normal", 2.0)] * 3
    for label, seconds in labels:
        for _ in range(int(seconds * 5)):
            ts = (T0 + timedelta(seconds=t)).isoformat()
            for camera, track in ((setup["a"], 4), (setup["b"], 9)):
                r = c.post("/detections", json={
                    "session_id": setup["s"], "camera_id": camera, "frame_ts": ts,
                    "tracks": [{**person(track), "head_label": label,
                                "body_label": "normal", "seat_id": "R2-C3"}]})
                assert r.status_code == 201, r.text
                results += r.json()["incidents"]
            t += 0.2
    created = [i for i in results if i["action"] == "created"]
    assert len(created) == 2                       # one record per camera
    assert created[0]["merged_into"] is None
    assert created[1]["merged_into"] == created[0]["incident_id"]
    alerts = shown(setup)
    assert len(alerts) == 1 and len(alerts[0]["also_seen_by"]) == 1


def test_pipeline_alerts_from_two_cameras_make_one_alert(setup):
    c = setup["client"]

    def alert(event_id, camera, track):
        return c.post("/events", json={
            "event_id": event_id, "timestamp": iso(5), "camera_id": camera,
            "track_id": track, "seat_id": "R1-C1", "behavior": "head_left"}).json()

    first = alert("e1", "CAM01", 3)
    second = alert("e2", "CAM02", 7)
    assert first["action"] == "created" and second["action"] == "created"
    assert [i["id"] for i in shown(setup)] == [first["incident_id"]]
    assert c.get(f"/incidents/{second['incident_id']}").json()["merged_into"] == \
        first["incident_id"]
