import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import iso, person, send

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 50


def token_of(headers):
    return headers["Authorization"].split(" ", 1)[1]


@pytest.fixture()
def ws_url(prof_headers):
    return f"/ws/alerts?token={token_of(prof_headers)}"


# ---------- connection rules ----------

@pytest.mark.parametrize("url", ["/ws/alerts", "/ws/alerts?token=garbage"])
def test_rejects_missing_or_bad_token(raw_client, url):
    with pytest.raises(WebSocketDisconnect) as exc:
        with raw_client.websocket_connect(url):
            pass
    assert exc.value.code == 1008


def test_pipeline_key_is_not_enough(raw_client, pipe_headers):
    with pytest.raises(WebSocketDisconnect):
        with raw_client.websocket_connect("/ws/alerts", headers=pipe_headers):
            pass


def test_token_in_authorization_header_works(raw_client, prof_headers):
    with raw_client.websocket_connect("/ws/alerts", headers=prof_headers) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "ping"
        assert msg["data"]["server_time"].endswith("Z")


def test_periodic_ping(raw_client, ws_url, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_WS_PING_SECONDS", "0.05")
    with raw_client.websocket_connect(ws_url) as ws:
        assert ws.receive_json()["type"] == "ping"
        assert ws.receive_json()["type"] == "ping"  # after the interval


def test_messages_from_the_app_are_ignored(raw_client, ws_url, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_WS_PING_SECONDS", "0.05")
    with raw_client.websocket_connect(ws_url) as ws:
        ws.receive_json()
        ws.send_text("hello")
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json()["type"] == "ping"  # still alive


# ---------- events ----------

def test_full_event_stream(client, ws_url):
    with client.websocket_connect(ws_url) as ws:
        assert ws.receive_json()["type"] == "ping"

        cam = client.post("/cameras", json={"camera_name": "Camera A"}).json()
        msg = ws.receive_json()
        assert msg == {"type": "camera.status", "data": msg["data"]}
        assert msg["data"]["camera_name"] == "Camera A"

        s = client.post("/sessions/start", json={"session_name": "Quiz"}).json()
        msg = ws.receive_json()
        assert msg["type"] == "session.status"
        assert msg["data"]["status"] == "running" and msg["data"]["id"] == s["id"]

        ctx = {"client": client, "s": s["id"], "a": cam["id"]}
        send(ctx, cam["id"], [person(1)])  # registered offline -> now online
        msg = ws.receive_json()
        assert msg["type"] == "camera.status" and msg["data"]["status"] == "online"
        send(ctx, cam["id"], [person(1)])  # already online: no message

        inc = client.post("/incidents", json={
            "session_id": s["id"], "camera_id": cam["id"], "track_id": 1,
            "behavior_type": "repeated_head_turning", "start_ts": iso(10),
            "end_ts": iso(8),
        }).json()
        msg = ws.receive_json()
        assert msg["type"] == "incident.created"
        assert msg["data"]["id"] == inc["id"]
        assert msg["data"]["review_status"] == "Pending"
        assert msg["data"]["start_ts"].endswith("Z")

        client.put(f"/incidents/{inc['id']}/extend", json={"end_ts": iso(1)})
        msg = ws.receive_json()
        assert msg["type"] == "incident.updated"
        assert msg["data"]["end_ts"] is not None

        client.post(f"/incidents/{inc['id']}/evidence",
                    files={"file": ("e.jpg", JPEG, "image/jpeg")})
        msg = ws.receive_json()
        assert msg["type"] == "incident.updated"
        assert msg["data"]["has_evidence"] is True

        client.put(f"/incidents/{inc['id']}/review",
                   json={"review_status": "Dismissed"})
        msg = ws.receive_json()
        assert msg["type"] == "incident.updated"
        assert msg["data"]["review_status"] == "Dismissed"

        client.put(f"/cameras/{cam['id']}/status", json={"status": "offline"})
        msg = ws.receive_json()
        assert msg["type"] == "camera.status" and msg["data"]["status"] == "offline"

        client.post(f"/sessions/{s['id']}/stop")
        msg = ws.receive_json()
        assert msg["type"] == "session.status" and msg["data"]["status"] == "stopped"


def test_no_message_for_rejected_or_unchanged_requests(client, ws_url, monkeypatch):
    monkeypatch.setenv("COMPROCTOR_WS_PING_SECONDS", "0.3")
    cam = client.post("/cameras", json={"camera_name": "Camera A"}).json()
    s = client.post("/sessions/start", json={"session_name": "Quiz"}).json()
    with client.websocket_connect(ws_url) as ws:
        assert ws.receive_json()["type"] == "ping"
        # rejected: duplicate camera, second session, unknown track
        client.post("/cameras", json={"camera_name": "Camera A"})
        client.post("/sessions/start", json={"session_name": "Again"})
        client.post("/incidents", json={
            "session_id": s["id"], "camera_id": cam["id"], "track_id": 99,
            "behavior_type": "repeated_head_turning",
        })
        # unchanged: camera already offline
        client.put(f"/cameras/{cam['id']}/status", json={"status": "offline"})
        # the next thing to arrive is the periodic ping, nothing else
        assert ws.receive_json()["type"] == "ping"


def test_every_connected_phone_gets_the_alert(client, ws_url):
    with client.websocket_connect(ws_url) as a, \
         client.websocket_connect(ws_url) as b:
        a.receive_json(), b.receive_json()
        client.post("/cameras", json={"camera_name": "Camera A"})
        assert a.receive_json()["type"] == "camera.status"
        assert b.receive_json()["type"] == "camera.status"


def test_disconnected_phone_does_not_break_requests(client, ws_url):
    with client.websocket_connect(ws_url) as ws:
        ws.receive_json()
    # the socket above is closed; publishing must still work
    r = client.post("/cameras", json={"camera_name": "Camera A"})
    assert r.status_code == 201
