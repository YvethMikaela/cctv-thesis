from datetime import timedelta

from conftest import iso, person, send
from evidence import evidence_root, purge_expired_evidence
from models import MonitoringSession
from timeutil import to_utc

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100


def new_incident(ctx, **over):
    send(ctx, ctx["a"], [person(1)])
    body = {
        "session_id": ctx["s"], "camera_id": ctx["a"], "track_id": 1,
        "behavior_type": "repeated_head_turning", "start_ts": iso(10),
    }
    body.update(over)
    r = ctx["client"].post("/incidents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def upload(c, incident_id, data=JPEG, name="e.jpg", ctype="image/jpeg"):
    return c.post(f"/incidents/{incident_id}/evidence",
                  files={"file": (name, data, ctype)})


def test_new_incident_has_no_evidence(setup):
    inc = new_incident(setup)
    assert inc["has_evidence"] is False
    assert setup["client"].get(f"/incidents/{inc['id']}/evidence").status_code == 404


def test_upload_then_view(setup):
    c = setup["client"]
    inc = new_incident(setup)
    r = upload(c, inc["id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_evidence"] is True
    assert body["evidence_path"].startswith(f"session{setup['s']}/camera{setup['a']}/")
    assert (evidence_root() / body["evidence_path"]).is_file()

    img = c.get(f"/incidents/{inc['id']}/evidence")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/jpeg"
    assert img.headers["cache-control"] == "no-store"
    assert img.content == JPEG


def test_upload_reuses_path_given_at_creation(setup):
    inc = new_incident(setup, evidence_path="session9/camera9/custom.jpg")
    r = upload(setup["client"], inc["id"])
    assert r.json()["evidence_path"] == "session9/camera9/custom.jpg"


def test_upload_rejects_non_jpeg_and_too_large(setup):
    c = setup["client"]
    inc = new_incident(setup)
    assert upload(c, inc["id"], data=b"\x89PNG....").status_code == 415
    big = JPEG + b"\x00" * (2 * 1024 * 1024)
    assert upload(c, inc["id"], data=big).status_code == 413
    assert upload(c, 999).status_code == 404


def test_evidence_needs_professor_and_upload_needs_pipeline(
    setup, raw_client, prof_headers, pipe_headers
):
    inc = new_incident(setup)
    raw_client.headers.clear()
    r = raw_client.post(f"/incidents/{inc['id']}/evidence",
                        files={"file": ("e.jpg", JPEG, "image/jpeg")},
                        headers=prof_headers)
    assert r.status_code == 403
    r = raw_client.post(f"/incidents/{inc['id']}/evidence",
                        files={"file": ("e.jpg", JPEG, "image/jpeg")},
                        headers=pipe_headers)
    assert r.status_code == 200
    assert raw_client.get(f"/incidents/{inc['id']}/evidence").status_code == 401
    assert raw_client.get(f"/incidents/{inc['id']}/evidence",
                          headers=pipe_headers).status_code == 403
    assert raw_client.get(f"/incidents/{inc['id']}/evidence",
                          headers=prof_headers).status_code == 200


def _end_session_days_ago(client, session_id, days):
    with client.db_factory() as db:
        s = db.get(MonitoringSession, session_id)
        s.status = "stopped"
        s.ended_at = to_utc() - timedelta(days=days)
        db.commit()


def test_purge_deletes_old_images_but_keeps_incident(setup, monkeypatch):
    c = setup["client"]
    inc = new_incident(setup)
    path = upload(c, inc["id"]).json()["evidence_path"]
    _end_session_days_ago(c, setup["s"], 31)
    monkeypatch.setenv("COMPROCTOR_EVIDENCE_RETENTION_DAYS", "30")

    r = c.post("/evidence/purge")
    assert r.json() == {"deleted": 1, "retention_days": 30}
    assert not (evidence_root() / path).exists()

    detail = c.get(f"/incidents/{inc['id']}").json()
    assert detail["has_evidence"] is False
    assert detail["evidence_deleted_at"] is not None
    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 404
    assert upload(c, inc["id"]).status_code == 409
    assert c.post("/evidence/purge").json()["deleted"] == 0  # idempotent


def test_purge_keeps_recent_and_running_sessions(setup):
    c = setup["client"]
    inc = new_incident(setup)
    upload(c, inc["id"])
    with c.db_factory() as db:
        assert purge_expired_evidence(db, days=30) == 0  # still running
    _end_session_days_ago(c, setup["s"], 2)
    with c.db_factory() as db:
        assert purge_expired_evidence(db, days=30) == 0  # too recent
    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 200
