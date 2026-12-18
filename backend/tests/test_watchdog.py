from datetime import timedelta

import anyio

import camera_watchdog
from camera_watchdog import mark_stale_cameras, watchdog_tick
from conftest import person, send
from models import CameraStatus, MonitoringSession
from timeutil import to_utc


def set_times(client, *, last_seen_ago=None, started_ago=None):
    with client.db_factory() as db:
        if last_seen_ago is not None:
            for cam in db.query(CameraStatus):
                cam.last_seen = to_utc() - timedelta(seconds=last_seen_ago)
                cam.last_heartbeat = cam.last_seen
        if started_ago is not None:
            for s in db.query(MonitoringSession):
                s.started_at = to_utc() - timedelta(seconds=started_ago)
        db.commit()


def statuses(client):
    return {c["camera_name"]: c["status"] for c in client.get("/cameras").json()}


def run_check(client, timeout=15):
    with client.db_factory() as db:
        return [c.camera_name for c in mark_stale_cameras(db, timeout=timeout)]


def test_silent_camera_goes_offline_and_returns_on_detections(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    send(setup, setup["b"], [])  # empty frame still counts as a heartbeat
    set_times(c, last_seen_ago=20, started_ago=60)
    send(setup, setup["b"], [])  # B keeps talking, A went silent

    assert run_check(c) == ["Camera A"]
    assert statuses(c) == {"Camera A": "offline", "Camera B": "online"}
    assert run_check(c) == []  # already offline: no repeat

    send(setup, setup["a"], [person(1)])
    assert statuses(c)["Camera A"] == "online"


def test_last_seen_is_kept_as_the_time_it_was_last_heard(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    set_times(c, last_seen_ago=40, started_ago=60)
    before = c.get("/cameras").json()[0]["last_seen"]
    run_check(c)
    after = c.get("/cameras").json()[0]
    assert after["status"] == "offline" and after["last_seen"] == before


def test_recent_camera_is_left_alone(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    set_times(c, last_seen_ago=5, started_ago=60)
    assert run_check(c) == []


def test_grace_period_after_session_start(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    # camera last heard long ago, but the session only just started
    set_times(c, last_seen_ago=300, started_ago=3)
    assert run_check(c) == []
    set_times(c, started_ago=20)
    assert run_check(c) == ["Camera A"]


def test_nothing_happens_without_a_running_session(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    c.post(f"/sessions/{setup['s']}/stop")
    set_times(c, last_seen_ago=600, started_ago=900)
    assert run_check(c) == []
    assert statuses(c)["Camera A"] == "online"


def test_timeout_zero_turns_it_off(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    set_times(c, last_seen_ago=600, started_ago=900)
    assert run_check(c, timeout=0) == []


def test_tick_pushes_camera_status_to_the_app(setup, monkeypatch):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    set_times(c, last_seen_ago=60, started_ago=120)

    sent = []

    async def fake_publish(event_type, payload):
        sent.append((event_type, payload.camera_name, payload.status))

    monkeypatch.setattr(camera_watchdog.realtime, "publish_async", fake_publish)
    anyio.run(watchdog_tick, c.db_factory)
    assert sent == [("camera.status", "Camera A", "offline")]


def test_settings_from_environment(monkeypatch):
    monkeypatch.setenv("COMPROCTOR_CAMERA_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("COMPROCTOR_WATCHDOG_INTERVAL", "2")
    assert camera_watchdog.camera_timeout() == 30
    assert camera_watchdog.check_interval() == 2


def test_camera_without_heartbeat_is_not_watched(setup):
    """A camera known only from alerts (POST /events) has no regular signal."""
    c = setup["client"]
    with c.db_factory() as db:
        cam = db.get(CameraStatus, setup["a"])
        cam.status = "online"
        cam.last_seen = to_utc() - timedelta(seconds=600)
        cam.last_heartbeat = None
        db.commit()
    set_times(c, started_ago=900)
    assert run_check(c) == []
    assert statuses(c)["Camera A"] == "online"
