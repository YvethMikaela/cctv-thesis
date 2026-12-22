"""Professor review of an incident: status, note (R1)."""
import csv
import io

import pytest

from conftest import person, send
from test_api import make_incident


@pytest.fixture()
def incident(setup):
    send(setup, setup["a"], [person(1)])
    return make_incident(setup).json()["id"]


def review(ctx, iid, **body):
    return ctx["client"].put(f"/incidents/{iid}/review", json=body)


def test_new_incident_has_no_note(setup, incident):
    assert setup["client"].get(f"/incidents/{incident}").json()["review_note"] is None


def test_note_is_saved_and_returned_everywhere(setup, incident):
    c = setup["client"]
    r = review(setup, incident, review_status="Dismissed",
               review_note="  Student was stretching.  ")
    assert r.status_code == 200
    assert r.json()["review_note"] == "Student was stretching."
    assert r.json()["reviewed_at"] is not None
    assert c.get(f"/incidents/{incident}").json()["review_note"] == "Student was stretching."
    assert c.get("/incidents").json()[0]["review_note"] == "Student was stretching."


def test_leaving_the_note_out_keeps_it(setup, incident):
    review(setup, incident, review_status="Reviewed", review_note="Checked the image.")
    r = review(setup, incident, review_status="Dismissed")
    assert r.json()["review_status"] == "Dismissed"
    assert r.json()["review_note"] == "Checked the image."


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_empty_or_null_note_clears_it(setup, incident, empty):
    review(setup, incident, review_status="Reviewed", review_note="Something")
    r = review(setup, incident, review_status="Reviewed", review_note=empty)
    assert r.status_code == 200
    assert r.json()["review_note"] is None


def test_note_length_limit(setup, incident):
    assert review(setup, incident, review_status="Reviewed",
                  review_note="x" * 2000).status_code == 200
    assert review(setup, incident, review_status="Reviewed",
                  review_note="x" * 2001).status_code == 422


def test_note_must_be_text(setup, incident):
    assert review(setup, incident, review_status="Reviewed",
                  review_note=123).status_code == 422


def test_note_is_in_the_csv_export(setup, incident):
    review(setup, incident, review_status="Dismissed", review_note="Hindi, nag-inat lang")
    text = setup["client"].get("/incidents/export").text
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0][-1] == "Review Note"
    assert rows[1][-1] == "Hindi, nag-inat lang"


def test_note_is_sent_to_the_app_over_websocket(setup, incident, prof_headers):
    c = setup["client"]
    token = prof_headers["Authorization"].split()[1]
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        assert ws.receive_json()["type"] == "ping"
        review(setup, incident, review_status="Reviewed", review_note="OK")
        msg = ws.receive_json()
    assert msg["type"] == "incident.updated"
    assert msg["data"]["review_note"] == "OK"

