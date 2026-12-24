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
    col = rows[0].index("Review Note")
    assert rows[1][col] == "Hindi, nag-inat lang"


def test_note_is_sent_to_the_app_over_websocket(setup, incident, prof_headers):
    c = setup["client"]
    token = prof_headers["Authorization"].split()[1]
    with c.websocket_connect(f"/ws/alerts?token={token}") as ws:
        assert ws.receive_json()["type"] == "ping"
        review(setup, incident, review_status="Reviewed", review_note="OK")
        msg = ws.receive_json()
    assert msg["type"] == "incident.updated"
    assert msg["data"]["review_note"] == "OK"



# ---------- R2: back to Pending ----------

def test_pending_reviewed_pending_round_trip(setup, incident):
    r = review(setup, incident, review_status="Reviewed", review_note="Checked.")
    assert r.json()["reviewed_by"] is not None
    r = review(setup, incident, review_status="Pending")
    assert r.status_code == 200
    body = r.json()
    assert body["review_status"] == "Pending"
    assert body["reviewed_at"] is None and body["reviewed_by"] is None
    assert body["review_note"] == "Checked."          # the note is kept
    r = review(setup, incident, review_status="Dismissed")
    assert r.json()["review_status"] == "Dismissed"
    assert r.json()["reviewed_at"] is not None


def test_pending_can_also_change_the_note(setup, incident):
    review(setup, incident, review_status="Dismissed", review_note="Old")
    r = review(setup, incident, review_status="Pending", review_note="")
    assert r.json()["review_note"] is None


def test_pending_incident_shows_in_the_pending_filter_again(setup, incident):
    c = setup["client"]
    review(setup, incident, review_status="Dismissed")
    assert c.get("/incidents?review_status=Pending").json() == []
    review(setup, incident, review_status="Pending")
    assert [i["id"] for i in c.get("/incidents?review_status=Pending").json()] == [incident]


@pytest.mark.parametrize("bad", ["pending", "Cheating", "", None, 1])
def test_other_status_values_are_rejected(setup, incident, bad):
    assert review(setup, incident, review_status=bad).status_code == 422
