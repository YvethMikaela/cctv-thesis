import os

import jwt
import pytest

from conftest import PROF_PASS, PROF_USER, iso, login, person
from models import User
from security import hash_password, verify_password


# ---------- passwords ----------

def test_password_hash_roundtrip_and_salt():
    h1, h2 = hash_password("secret"), hash_password("secret")
    assert h1 != h2  # random salt
    assert verify_password("secret", h1)
    assert not verify_password("wrong", h1)
    assert not verify_password("secret", "garbage")


# ---------- login ----------

def test_login_returns_token_and_user(raw_client):
    r = login(raw_client)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 8 * 60 * 60
    assert body["user"]["username"] == PROF_USER
    assert "password_hash" not in body["user"]


@pytest.mark.parametrize("user,pw", [(PROF_USER, "nope"), ("ghost", PROF_PASS)])
def test_login_rejects_bad_credentials_with_same_message(raw_client, user, pw):
    r = login(raw_client, user, pw)
    assert r.status_code == 401
    assert r.json()["detail"] == "Incorrect username or password."


def test_inactive_user_cannot_login_or_use_old_token(raw_client, prof_headers):
    with raw_client.db_factory() as db:
        db.query(User).update({"is_active": False})
        db.commit()
    assert login(raw_client).status_code == 401
    assert raw_client.get("/auth/me", headers=prof_headers).status_code == 401


def test_me(raw_client, prof_headers):
    r = raw_client.get("/auth/me", headers=prof_headers)
    assert r.status_code == 200 and r.json()["username"] == PROF_USER


def test_bad_expired_or_forged_tokens_are_rejected(raw_client):
    def call(token):
        return raw_client.get(
            "/auth/me", headers={"Authorization": f"Bearer {token}"}
        ).status_code

    assert call("not-a-jwt") == 401
    forged = jwt.encode({"sub": "1", "exp": 9999999999},
                        "some-other-secret-key-of-32-bytes!!", algorithm="HS256")
    assert call(forged) == 401
    expired = jwt.encode({"sub": "1", "exp": 1},
                         os.environ["COMPROCTOR_SECRET_KEY"], algorithm="HS256")
    assert call(expired) == 401


# ---------- role separation ----------

def test_no_credentials_is_401_everywhere(raw_client):
    c = raw_client
    assert c.get("/cameras").status_code == 401
    assert c.get("/sessions").status_code == 401
    assert c.get("/incidents").status_code == 401
    assert c.post("/sessions/start", json={"session_name": "x"}).status_code == 401
    assert c.post("/cameras", json={"camera_name": "x"}).status_code == 401
    assert c.get("/incidents/1/evidence").status_code == 401


def test_wrong_pipeline_key_is_401(raw_client):
    r = raw_client.post("/cameras", json={"camera_name": "x"},
                        headers={"X-API-Key": "wrong"})
    assert r.status_code == 401


def test_professor_cannot_call_pipeline_endpoints(raw_client, prof_headers):
    r = raw_client.post("/cameras", json={"camera_name": "Cam"},
                        headers=prof_headers)
    assert r.status_code == 403


def test_pipeline_cannot_call_professor_endpoints(raw_client, pipe_headers):
    c = raw_client
    r = c.post("/sessions/start", json={"session_name": "x"}, headers=pipe_headers)
    assert r.status_code == 403
    assert c.get("/incidents", headers=pipe_headers).status_code == 403
    assert c.put("/incidents/1/review", json={"review_status": "Reviewed"},
                 headers=pipe_headers).status_code == 403


def test_pipeline_endpoints_return_503_without_configured_key(
    raw_client, pipe_headers, monkeypatch
):
    monkeypatch.delenv("COMPROCTOR_PIPELINE_KEY")
    r = raw_client.post("/cameras", json={"camera_name": "x"}, headers=pipe_headers)
    assert r.status_code == 503


def test_full_flow_with_separate_roles(raw_client, prof_headers, pipe_headers):
    c = raw_client
    cam = c.post("/cameras", json={"camera_name": "Camera A"},
                 headers=pipe_headers).json()["id"]
    assert c.get("/cameras", headers=prof_headers).status_code == 200

    assert c.get("/sessions/active", headers=pipe_headers).status_code == 404
    s = c.post("/sessions/start", json={"session_name": "Quiz"},
               headers=prof_headers).json()
    me = c.get("/auth/me", headers=prof_headers).json()
    assert s["started_by"] == me["id"]

    active = c.get("/sessions/active", headers=pipe_headers).json()
    assert active["id"] == s["id"]

    c.post("/detections", headers=pipe_headers, json={
        "session_id": s["id"], "camera_id": cam, "frame_ts": iso(),
        "tracks": [person(1)],
    }).raise_for_status()
    inc = c.post("/incidents", headers=pipe_headers, json={
        "session_id": s["id"], "camera_id": cam, "track_id": 1,
        "behavior_type": "repeated_head_turning", "start_ts": iso(5),
    }).json()

    r = c.put(f"/incidents/{inc['id']}/review",
              json={"review_status": "Reviewed"}, headers=prof_headers)
    assert r.status_code == 200
    assert r.json()["reviewed_by"] == me["id"]
