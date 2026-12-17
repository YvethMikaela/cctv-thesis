import pytest
from fastapi.testclient import TestClient

import auth
from auth import create_access_token, hash_password, verify_password
from conftest import PIPELINE_KEY, TEST_PASSWORD, TEST_USER, iso, person
from main import app


def login(c, user=TEST_USER, password=TEST_PASSWORD):
    return c.post("/auth/login", data={"username": user, "password": password})


# ---------- passwords ----------

def test_password_is_hashed_salted_and_verifiable():
    h1, h2 = hash_password("secret-pass-1"), hash_password("secret-pass-1")
    assert h1.startswith("scrypt$") and "secret-pass-1" not in h1
    assert h1 != h2  # different salts
    assert verify_password("secret-pass-1", h1)
    assert not verify_password("wrong", h1)
    assert not verify_password("x", "garbage")


# ---------- login ----------

def test_login_success(anon):
    r = login(anon)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["access_token"]
    assert body["expires_in"] > 0


def test_login_is_case_insensitive_on_username(anon):
    assert login(anon, user=TEST_USER.upper()).status_code == 200


def test_wrong_password_and_unknown_user_give_the_same_error(anon):
    a = login(anon, password="nope-nope-1")
    b = login(anon, user="nobody", password="nope-nope-1")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_is_locked_after_too_many_failures(anon):
    for _ in range(auth.MAX_FAILED_LOGINS):
        assert login(anon, password="bad-bad-bad").status_code == 401
    assert login(anon).status_code == 429  # even the correct password


def test_successful_login_clears_failure_count(anon):
    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        login(anon, password="bad-bad-bad")
    assert login(anon).status_code == 200
    for _ in range(auth.MAX_FAILED_LOGINS - 1):
        assert login(anon, password="bad-bad-bad").status_code == 401


def test_inactive_user_cannot_login_or_use_old_token(client, anon):
    from conftest import TEST_USER as name
    from database import get_db
    token = login(anon).json()["access_token"]
    db = next(app.dependency_overrides[get_db]())
    from models import User
    db.query(User).filter(User.username == name).one().is_active = False
    db.commit()
    assert login(anon).status_code == 401
    r = anon.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


# ---------- tokens ----------

def test_me_requires_a_valid_token(anon):
    assert anon.get("/auth/me").status_code == 401
    token = login(anon).json()["access_token"]
    r = anon.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["username"] == TEST_USER


def test_tampered_and_expired_tokens_are_rejected(anon):
    token = login(anon).json()["access_token"]
    bad = token[:-3] + ("aaa" if token[-3:] != "aaa" else "bbb")
    assert anon.get("/auth/me", headers={"Authorization": f"Bearer {bad}"}).status_code == 401

    expired = create_access_token(1, minutes=-1)
    assert anon.get("/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


# ---------- access control ----------

OPEN = [("GET", "/")]

PROFESSOR_ONLY = [
    ("POST", "/sessions/start"),
    ("POST", "/sessions/1/stop"),
    ("PUT", "/incidents/1/review"),
    ("GET", "/incidents/export"),
    ("GET", "/auth/me"),
]
PIPELINE_ONLY = [
    ("POST", "/detections"),
    ("POST", "/incidents"),
    ("PUT", "/incidents/1/extend"),
]
EITHER = [
    ("GET", "/cameras"),
    ("POST", "/cameras"),
    ("PUT", "/cameras/1/status"),
    ("GET", "/sessions"),
    ("GET", "/incidents"),
    ("GET", "/incidents/1"),
    ("GET", "/sessions/1/counts"),
    ("GET", "/sessions/1/cameras/1/counts"),
]


def call(c, method, path):
    return c.request(method, path, json={})


def test_open_endpoint_needs_no_login(anon):
    for method, path in OPEN:
        assert call(anon, method, path).status_code == 200


@pytest.mark.parametrize("method,path", PROFESSOR_ONLY + PIPELINE_ONLY + EITHER)
def test_everything_else_rejects_anonymous_callers(anon, method, path):
    assert call(anon, method, path).status_code == 401


@pytest.mark.parametrize("method,path", PROFESSOR_ONLY)
def test_professor_endpoints_reject_the_pipeline_key(pipeline_only, method, path):
    assert call(pipeline_only, method, path).status_code == 401


@pytest.mark.parametrize("method,path", PIPELINE_ONLY)
def test_pipeline_endpoints_reject_a_professor_token(professor_only, method, path):
    assert call(professor_only, method, path).status_code == 401


@pytest.mark.parametrize("method,path", EITHER)
def test_shared_endpoints_accept_either_credential(professor_only, pipeline_only, method, path):
    assert call(professor_only, method, path).status_code != 401
    assert call(pipeline_only, method, path).status_code != 401


def test_wrong_api_key_is_rejected(anon):
    r = anon.post("/detections", json={}, headers={"X-API-Key": "wrong-key"})
    assert r.status_code == 401


def test_professor_can_start_session_pipeline_can_send_data(professor_only, pipeline_only):
    cam = pipeline_only.post("/cameras", json={"camera_name": "Cam"}).json()["id"]
    sid = professor_only.post("/sessions/start", json={"session_name": "Q"}).json()["id"]
    r = pipeline_only.post("/detections", json={
        "session_id": sid, "camera_id": cam, "timestamp": iso(), "tracks": [person(1)],
    })
    assert r.status_code == 201
    # the pipeline cannot review incidents; only the professor can
    assert pipeline_only.put("/incidents/1/review", json={"review_status": "Reviewed"}).status_code == 401
