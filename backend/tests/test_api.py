from conftest import iso, person, send


# ---------- tracking / counts ----------

def test_same_track_id_on_two_cameras_stays_separate(setup):
    c = setup["client"]
    assert send(setup, setup["a"], [person(1), person(2)]).status_code == 201
    assert send(setup, setup["b"], [person(1)]).status_code == 201

    a = c.get(f"/sessions/{setup['s']}/cameras/{setup['a']}/counts").json()
    b = c.get(f"/sessions/{setup['s']}/cameras/{setup['b']}/counts").json()
    assert a["total_tracks_seen"] == 2
    assert b["total_tracks_seen"] == 1  # track_id 1 on B is NOT merged with A


def test_all_counts_are_listed_per_camera_never_summed(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1), person(2)])
    send(setup, setup["b"], [person(1)])
    rows = c.get(f"/sessions/{setup['s']}/counts").json()
    assert len(rows) == 2
    assert {r["camera_name"]: r["active_tracks"] for r in rows} == {
        "Camera A": 2, "Camera B": 1,
    }


def test_repeated_frames_do_not_duplicate_tracks(setup):
    c = setup["client"]
    r1 = send(setup, setup["a"], [person(1)])
    r2 = send(setup, setup["a"], [person(1)])
    assert r1.json() == {"received": 1, "new_tracks": 1, "incidents": []}
    assert r2.json() == {"received": 1, "new_tracks": 0, "incidents": []}
    counts = c.get(f"/sessions/{setup['s']}/cameras/{setup['a']}/counts").json()
    assert counts["total_tracks_seen"] == 1


def test_track_disappears_and_returns(setup):
    c = setup["client"]
    url = f"/sessions/{setup['s']}/cameras/{setup['a']}/counts?window_seconds=5"

    send(setup, setup["a"], [person(7)], ts=iso(60))  # seen a minute ago
    counts = c.get(url).json()
    assert counts["active_tracks"] == 0
    assert counts["total_tracks_seen"] == 1

    send(setup, setup["a"], [person(7)])  # comes back, same tracker ID
    counts = c.get(url).json()
    assert counts["active_tracks"] == 1
    assert counts["total_tracks_seen"] == 1  # still one track, not two


def test_out_of_order_old_frame_does_not_move_last_seen_back(setup):
    c = setup["client"]
    url = f"/sessions/{setup['s']}/cameras/{setup['a']}/counts?window_seconds=5"
    send(setup, setup["a"], [person(1)])
    send(setup, setup["a"], [person(1)], ts=iso(120))  # late/old frame
    assert c.get(url).json()["active_tracks"] == 1


def test_naive_timestamp_is_accepted(setup):
    r = send(setup, setup["a"], [person(1)], ts="2026-12-03T10:00:00")
    assert r.status_code == 201


def test_empty_frame_is_ok(setup):
    r = send(setup, setup["a"], [])
    assert r.status_code == 201
    assert r.json() == {"received": 0, "new_tracks": 0, "incidents": []}


def test_detection_rejected_when_session_stopped(setup):
    c = setup["client"]
    c.post(f"/sessions/{setup['s']}/stop")
    assert send(setup, setup["a"], [person(1)]).status_code == 409


def test_detection_rejected_for_unknown_camera_or_session(setup):
    assert send(setup, 999, [person(1)]).status_code == 404
    r = setup["client"].post(
        "/detections",
        json={"session_id": 999, "camera_id": setup["a"],
              "frame_ts": iso(), "tracks": []},
    )
    assert r.status_code == 404


def test_detection_validation_errors(setup):
    assert send(setup, setup["a"], [person(1), person(1)]).status_code == 422
    assert send(setup, setup["a"], [person(1, conf=1.5)]).status_code == 422
    assert send(setup, setup["a"], [person(-1)]).status_code == 422
    bad_box = person(1, x1=100, x2=10)
    assert send(setup, setup["a"], [bad_box]).status_code == 422


# ---------- sessions / cameras ----------

def test_only_one_running_session(setup):
    r = setup["client"].post("/sessions/start", json={"session_name": "Quiz 2"})
    assert r.status_code == 409


def test_stop_session_twice_conflicts(setup):
    c = setup["client"]
    assert c.post(f"/sessions/{setup['s']}/stop").status_code == 200
    assert c.post(f"/sessions/{setup['s']}/stop").status_code == 409


def test_duplicate_camera_name_conflicts(setup):
    r = setup["client"].post("/cameras", json={"camera_name": "Camera A"})
    assert r.status_code == 409


def test_camera_status_update(setup):
    c = setup["client"]
    r = c.put(f"/cameras/{setup['a']}/status", json={"status": "offline"})
    assert r.status_code == 200 and r.json()["status"] == "offline"
    assert c.put(f"/cameras/{setup['a']}/status", json={"status": "broken"}).status_code == 422
    assert c.put("/cameras/999/status", json={"status": "online"}).status_code == 404


# ---------- incidents ----------

def make_incident(ctx, **over):
    body = {
        "session_id": ctx["s"],
        "camera_id": ctx["a"],
        "track_id": 1,
        "behavior_type": "repeated_head_turning",
        "start_ts": iso(10),
        "end_ts": iso(5),
        "evidence_path": "session1/cam_a/inc1.jpg",
    }
    body.update(over)
    return ctx["client"].post("/incidents", json=body)


def test_incident_defaults_to_pending_and_links_camera_and_track(setup):
    send(setup, setup["a"], [person(1)])
    r = make_incident(setup)
    assert r.status_code == 201
    data = r.json()
    assert data["review_status"] == "Pending"
    assert data["camera_name"] == "Camera A"
    assert data["track_id"] == 1


def test_incident_requires_existing_track_on_that_camera(setup):
    send(setup, setup["a"], [person(1)])  # track 1 exists on A only
    r = make_incident(setup, camera_id=setup["b"], track_id=1)
    assert r.status_code == 404


def test_incident_without_track_is_allowed(setup):
    assert make_incident(setup, track_id=None).status_code == 201


def test_incident_rejected_for_stopped_session_unknown_camera(setup):
    send(setup, setup["a"], [person(1)])
    assert make_incident(setup, camera_id=999, track_id=None).status_code == 404
    setup["client"].post(f"/sessions/{setup['s']}/stop")
    assert make_incident(setup).status_code == 409


def test_incident_rejects_bad_behavior_and_unsafe_paths(setup):
    assert make_incident(setup, track_id=None, behavior_type="cheating").status_code == 422
    for bad in ["../secret.jpg", "/etc/passwd", "C:\\x\\y.jpg", "a/../../b.jpg"]:
        r = make_incident(setup, track_id=None, evidence_path=bad)
        assert r.status_code == 422, bad


def test_incident_rejects_end_before_start(setup):
    r = make_incident(setup, track_id=None, start_ts=iso(1), end_ts=iso(50))
    assert r.status_code == 422


def test_review_workflow(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    iid = make_incident(setup).json()["id"]

    r = c.put(f"/incidents/{iid}/review", json={"review_status": "Reviewed"})
    assert r.status_code == 200
    assert r.json()["review_status"] == "Reviewed"
    assert r.json()["reviewed_at"] is not None

    r = c.put(f"/incidents/{iid}/review", json={"review_status": "Dismissed"})
    assert r.json()["review_status"] == "Dismissed"

    assert c.put(f"/incidents/{iid}/review", json={"review_status": "Cheating"}).status_code == 422
    assert c.put("/incidents/999/review", json={"review_status": "Reviewed"}).status_code == 404


def test_incident_filters(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    send(setup, setup["b"], [person(2)])
    make_incident(setup)
    make_incident(setup, camera_id=setup["b"], track_id=2)

    assert len(c.get("/incidents").json()) == 2
    assert len(c.get(f"/incidents?camera_id={setup['b']}").json()) == 1
    assert len(c.get("/incidents?review_status=Dismissed").json()) == 0
    assert c.get("/incidents?review_status=Nonsense").status_code == 422


def test_get_incident_detail_and_404(setup):
    iid = make_incident(setup, track_id=None).json()["id"]
    assert setup["client"].get(f"/incidents/{iid}").status_code == 200
    assert setup["client"].get("/incidents/999").status_code == 404


def test_csv_export(setup):
    send(setup, setup["a"], [person(1)])
    make_incident(setup)
    r = setup["client"].get("/incidents/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("Incident ID,Session ID,Camera ID")
    assert len(lines) == 2
    assert "Camera A" in lines[1] and "repeated_head_turning" in lines[1]
    assert "Seat ID" in lines[0]


def test_incident_with_seat(setup):
    send(setup, setup["a"], [person(1)])
    r = make_incident(setup, seat_id="R3-C4")
    assert r.status_code == 201 and r.json()["seat_id"] == "R3-C4"
    assert make_incident(setup, track_id=None, seat_id="bad seat!").status_code == 422


def test_pose_fields_are_optional_and_validated(setup):
    ok = person(1)
    ok.update({"pose_label": "head_left", "head_yaw": -35.5, "torso_tilt": 4.0})
    assert send(setup, setup["a"], [ok]).status_code == 201

    no_pose = person(2)  # unreliable data: no pose fields at all
    assert send(setup, setup["a"], [no_pose]).status_code == 201

    bad = person(3)
    bad["pose_label"] = "cheating"
    assert send(setup, setup["a"], [bad]).status_code == 422
    bad = person(4)
    bad["head_yaw"] = 400
    assert send(setup, setup["a"], [bad]).status_code == 422


# ---------- timezone ----------

def _is_utc_aware(value: str) -> bool:
    from datetime import datetime, timedelta
    dt = datetime.fromisoformat(value)
    return dt.tzinfo is not None and dt.utcoffset() == timedelta(0)


def test_responses_always_carry_utc_timezone(setup):
    c = setup["client"]
    sessions = c.get("/sessions").json()
    assert _is_utc_aware(sessions[0]["started_at"])

    c.put(f"/cameras/{setup['a']}/status", json={"status": "online"})
    cams = c.get("/cameras").json()
    assert _is_utc_aware(next(x for x in cams if x["id"] == setup["a"])["last_seen"])

    send(setup, setup["a"], [person(1)])
    inc = make_incident(setup).json()
    assert _is_utc_aware(inc["start_ts"]) and _is_utc_aware(inc["end_ts"])
    assert _is_utc_aware(c.get(f"/incidents/{inc['id']}").json()["start_ts"])

    reviewed = c.put(f"/incidents/{inc['id']}/review",
                     json={"review_status": "Reviewed"}).json()
    assert _is_utc_aware(reviewed["reviewed_at"])


def test_naive_input_is_treated_as_utc_and_returned_with_timezone(setup):
    r = make_incident(setup, track_id=None,
                      start_ts="2026-12-03T10:00:00", end_ts="2026-12-03T10:00:30")
    data = r.json()
    assert data["start_ts"].startswith("2026-12-03T10:00:00")
    assert _is_utc_aware(data["start_ts"])


def test_csv_timestamps_include_timezone(setup):
    make_incident(setup, track_id=None)
    row = setup["client"].get("/incidents/export").text.strip().splitlines()[1]
    assert "+00:00" in row


# ---------- duplicate prevention / extend ----------

def test_duplicate_incident_within_cooldown_is_rejected(setup):
    send(setup, setup["a"], [person(1)])
    first = make_incident(setup, start_ts=iso(300), end_ts=iso(290))
    assert first.status_code == 201
    dup = make_incident(setup, start_ts=iso(280), end_ts=iso(270))  # 10 s later
    assert dup.status_code == 409
    assert dup.json()["detail"]["existing_incident_id"] == first.json()["id"]


def test_incident_after_cooldown_is_allowed(setup):
    send(setup, setup["a"], [person(1)])
    assert make_incident(setup, start_ts=iso(300), end_ts=iso(290)).status_code == 201
    assert make_incident(setup, start_ts=iso(100), end_ts=iso(90)).status_code == 201


def test_other_behavior_or_camera_is_not_a_duplicate(setup):
    send(setup, setup["a"], [person(1)])
    send(setup, setup["b"], [person(1)])
    assert make_incident(setup, start_ts=iso(300), end_ts=iso(290)).status_code == 201
    assert make_incident(setup, behavior_type="sustained_lateral_leaning",
                         start_ts=iso(295), end_ts=iso(290)).status_code == 201
    assert make_incident(setup, camera_id=setup["b"],
                         start_ts=iso(295), end_ts=iso(290)).status_code == 201


def test_extend_moves_end_later_only(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    inc = make_incident(setup, start_ts=iso(100), end_ts=iso(90)).json()

    r = c.put(f"/incidents/{inc['id']}/extend", json={"end_ts": iso(60)})
    assert r.status_code == 200
    assert r.json()["end_ts"] > inc["end_ts"]

    later = r.json()["end_ts"]
    r = c.put(f"/incidents/{inc['id']}/extend", json={"end_ts": iso(95)})
    assert r.json()["end_ts"] == later  # earlier value is ignored


def test_extend_validation(setup):
    c = setup["client"]
    send(setup, setup["a"], [person(1)])
    inc = make_incident(setup, start_ts=iso(100), end_ts=iso(90)).json()
    assert c.put(f"/incidents/{inc['id']}/extend", json={"end_ts": iso(200)}).status_code == 422
    assert c.put("/incidents/999/extend", json={"end_ts": iso(1)}).status_code == 404
