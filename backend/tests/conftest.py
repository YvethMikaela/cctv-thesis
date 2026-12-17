import os

# Test secrets must be set BEFORE the app is imported.
os.environ["JWT_SECRET"] = "test-jwt-secret-test-jwt-secret-0123456789"
os.environ["PIPELINE_API_KEY"] = "test-pipeline-key"

from datetime import datetime, timedelta, timezone

import base64

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth
from auth import hash_password
from database import Base, get_db
from main import app
from models import User

TEST_USER = "prof_test"
TEST_PASSWORD = "correct-horse-9"
PIPELINE_KEY = os.environ["PIPELINE_API_KEY"]


TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABsSFBcUERsXFhceHBsgKEIrKCUlKFE6PTBCYFVlZF9V"
    "XVtqeJmBanGQc1tdhbWGkJ6jq62rZ4C8ybqmx5moq6T/2wBDARweHigjKE4rK06kbl1upKSkpKSk"
    "pKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKT/wAARCAAQABADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDCooop"
    "gf/Z"
)
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # signature is all we check
)


def iso(seconds_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def person(track_id, conf=0.9, x1=10, y1=10, x2=100, y2=200):
    return {
        "track_id": track_id,
        "box": [x1, y1, x2, y2],
        "person_confidence": conf,
    }


@pytest.fixture(autouse=True)
def _evidence_dir(tmp_path, monkeypatch):
    """Every test gets its own empty evidence folder."""
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    return tmp_path / "evidence"


@pytest.fixture(autouse=True)
def _reset_login_limiter():
    auth.reset_login_limiter()
    yield
    auth.reset_login_limiter()


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override

    db = TestingSession()
    db.add(User(username=TEST_USER, password_hash=hash_password(TEST_PASSWORD)))
    db.commit()
    db.close()

    # No context manager: skips lifespan/real DB.
    # This client is authenticated as BOTH a professor and the pipeline, so
    # the functional tests can call every endpoint.
    c = TestClient(app)
    token = c.post(
        "/auth/login", data={"username": TEST_USER, "password": TEST_PASSWORD}
    ).json()["access_token"]
    c.headers.update(
        {"Authorization": f"Bearer {token}", "X-API-Key": PIPELINE_KEY}
    )
    yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def anon(client):
    """A client with NO credentials (shares the same test database)."""
    return TestClient(app)


@pytest.fixture()
def professor_only(client):
    """Only the professor bearer token, no pipeline key."""
    c = TestClient(app)
    c.headers["Authorization"] = client.headers["Authorization"]
    return c


@pytest.fixture()
def pipeline_only(client):
    """Only the pipeline key, no professor token."""
    c = TestClient(app)
    c.headers["X-API-Key"] = PIPELINE_KEY
    return c


@pytest.fixture()
def setup(client):
    cam_a = client.post("/cameras", json={"camera_name": "Camera A"}).json()
    cam_b = client.post("/cameras", json={"camera_name": "Camera B"}).json()
    session = client.post("/sessions/start", json={"session_name": "Quiz 1"}).json()
    return {"client": client, "a": cam_a["id"], "b": cam_b["id"], "s": session["id"]}


def send(ctx, camera, tracks, ts=None):
    return ctx["client"].post(
        "/detections",
        json={
            "session_id": ctx["s"],
            "camera_id": camera,
            "timestamp": ts or iso(),
            "tracks": tracks,
        },
    )
