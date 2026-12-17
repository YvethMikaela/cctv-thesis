from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base, get_db
from main import app


def iso(seconds_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def person(track_id, conf=0.9, x1=10, y1=10, x2=100, y2=200):
    return {
        "track_id": track_id,
        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
        "person_confidence": conf,
    }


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
    yield TestClient(app)  # no context manager: skips lifespan/real DB
    app.dependency_overrides.clear()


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
