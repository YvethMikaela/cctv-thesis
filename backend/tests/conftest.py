import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ["COMPROCTOR_SECRET_KEY"] = "test-secret-key-that-is-at-least-32-bytes-long"
os.environ["COMPROCTOR_PIPELINE_KEY"] = "test-pipeline-key"

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base, get_db
from main import app
from models import User
from rule_engine import engine as rule_engine
from security import hash_password

PIPELINE_KEY = "test-pipeline-key"
PROF_USER, PROF_PASS = "prof.test", "correct-horse"


def iso(seconds_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def person(track_id, conf=0.9, x1=10, y1=10, x2=100, y2=200):
    return {
        "track_id": track_id,
        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
        "person_confidence": conf,
    }


@pytest.fixture()
def raw_client(monkeypatch, tmp_path):
    """Client with NO credentials, a fresh in-memory DB, one professor
    account and a temporary evidence folder."""
    monkeypatch.setenv("COMPROCTOR_EVIDENCE_DIR", str(tmp_path / "evidence"))
    rule_engine.reset()  # no rule state carried over between tests
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with TestingSession() as db:
        db.add(User(username=PROF_USER, password_hash=hash_password(PROF_PASS),
                    full_name="Prof. Test"))
        db.commit()

    def override():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    c = TestClient(app)  # no context manager: skips lifespan/real DB
    c.db_factory = TestingSession
    yield c
    app.dependency_overrides.clear()


def login(c, username=PROF_USER, password=PROF_PASS):
    return c.post("/auth/login",
                  json={"username": username, "password": password})


@pytest.fixture()
def prof_headers(raw_client):
    token = login(raw_client).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def pipe_headers():
    return {"X-API-Key": PIPELINE_KEY}


@pytest.fixture()
def client(raw_client, prof_headers, pipe_headers):
    """Client that sends both the professor token and the pipeline key, so
    the older endpoint tests can call everything. Role separation is tested
    in test_auth.py with raw_client."""
    raw_client.headers.update({**prof_headers, **pipe_headers})
    return raw_client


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
            "frame_ts": ts or iso(),
            "tracks": tracks,
        },
    )
