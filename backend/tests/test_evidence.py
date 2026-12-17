import pytest

from conftest import TINY_JPEG, TINY_PNG, iso, person, send
from database import get_db
from main import app
from models import Incident


def make_incident(client, setup, **over):
    send(setup, setup["a"], [person(1)])
    body = {
        "session_id": setup["s"], "camera_id": setup["a"], "track_id": 1,
        "behavior_type": "repeated_head_turning",
        "start_ts": iso(10), "end_ts": iso(5),
        "evidence_path": "session1/camera1/track1_head_1.jpg",
    }
    body.update(over)
    r = client.post("/incidents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def upload(c, incident_id, data=TINY_JPEG, name="evidence.jpg", ctype="image/jpeg"):
    return c.post(f"/incidents/{incident_id}/evidence", files={"file": (name, data, ctype)})


def test_new_incident_has_no_evidence_yet(setup):
    inc = make_incident(setup["client"], setup)
    assert inc["evidence_available"] is False
    assert setup["client"].get(f"/incidents/{inc['id']}/evidence").status_code == 404


def test_upload_then_download_round_trip(setup):
    c = setup["client"]
    inc = make_incident(c, setup)

    r = upload(c, inc["id"])
    assert r.status_code == 200
    assert r.json()["evidence_available"] is True

    got = c.get(f"/incidents/{inc['id']}/evidence")
    assert got.status_code == 200
    assert got.content == TINY_JPEG
    assert got.headers["content-type"] == "image/jpeg"
    assert "no-store" in got.headers["cache-control"]
    assert got.headers["x-content-type-options"] == "nosniff"


def test_list_and_detail_report_evidence_availability(setup):
    c = setup["client"]
    inc = make_incident(c, setup)
    assert c.get(f"/incidents/{inc['id']}").json()["evidence_available"] is False
    upload(c, inc["id"])
    assert c.get(f"/incidents/{inc['id']}").json()["evidence_available"] is True
    assert c.get("/incidents").json()[0]["evidence_available"] is True


def test_upload_assigns_a_path_when_incident_has_none(setup):
    c = setup["client"]
    inc = make_incident(c, setup, evidence_path=None)
    r = upload(c, inc["id"])
    assert r.status_code == 200
    assert r.json()["evidence_path"] == f"session{setup['s']}/camera{setup['a']}/incident{inc['id']}.jpeg"
    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 200


def test_png_is_served_as_png(setup):
    c = setup["client"]
    inc = make_incident(c, setup, evidence_path="s1/c1/shot.png")
    assert upload(c, inc["id"], TINY_PNG, "x.png", "image/png").status_code == 200
    assert c.get(f"/incidents/{inc['id']}/evidence").headers["content-type"] == "image/png"


def test_non_images_are_rejected_even_if_named_jpg(setup):
    c = setup["client"]
    inc = make_incident(c, setup)
    r = upload(c, inc["id"], b"<html>not an image</html>", "evil.jpg", "image/jpeg")
    assert r.status_code == 415
    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 404


def test_oversized_upload_is_rejected(setup):
    c = setup["client"]
    inc = make_incident(c, setup)
    big = TINY_JPEG + b"\x00" * (5 * 1024 * 1024)
    assert upload(c, inc["id"], big).status_code == 413


def test_unknown_incident_returns_404(setup):
    c = setup["client"]
    assert upload(c, 999).status_code == 404
    assert c.get("/incidents/999/evidence").status_code == 404


def test_missing_file_on_disk_is_404_not_500(setup, _evidence_dir):
    c = setup["client"]
    inc = make_incident(c, setup)
    upload(c, inc["id"])
    for f in _evidence_dir.rglob("*.jpg"):
        f.unlink()
    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 404
    assert c.get(f"/incidents/{inc['id']}").json()["evidence_available"] is False


@pytest.mark.parametrize("bad", ["../secret.jpg", "../../etc/passwd", "/etc/passwd"])
def test_path_traversal_in_the_database_cannot_read_outside_evidence(setup, tmp_path, bad):
    """Even if a bad path got into the DB some other way, it is never served."""
    c = setup["client"]
    (tmp_path / "secret.jpg").write_bytes(TINY_JPEG)  # sits OUTSIDE evidence/
    inc = make_incident(c, setup)

    db = next(app.dependency_overrides[get_db]())
    db.query(Incident).filter(Incident.id == inc["id"]).one().evidence_path = bad
    db.commit()

    assert c.get(f"/incidents/{inc['id']}/evidence").status_code == 404
    assert upload(c, inc["id"]).status_code == 422  # and uploads refuse to write there


# ---------- who is allowed ----------

def test_upload_is_pipeline_only_and_download_is_professor_only(setup, anon, professor_only, pipeline_only):
    c = setup["client"]
    inc = make_incident(c, setup)
    i = inc["id"]

    assert upload(anon, i).status_code == 401
    assert upload(professor_only, i).status_code == 401      # token is not enough
    assert upload(pipeline_only, i).status_code == 200

    assert anon.get(f"/incidents/{i}/evidence").status_code == 401
    assert pipeline_only.get(f"/incidents/{i}/evidence").status_code == 401  # key is not enough
    assert professor_only.get(f"/incidents/{i}/evidence").status_code == 200
