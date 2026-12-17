"""
Backend for the mobile app.
Run:  uvicorn src.api:app --host 0.0.0.0 --port 8000
Docs: http://localhost:8000/docs
"""
import os
import sqlite3
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

DB_PATH = os.environ.get("COMPROCTOR_DB", "comproctor.db")
EVIDENCE_DIR = os.environ.get("COMPROCTOR_EVIDENCE", "evidence")
VALID_STATUSES = {"Pending", "Reviewed", "Dismissed"}

os.makedirs(EVIDENCE_DIR, exist_ok=True)
app = FastAPI(title="COMPROCTOR API")
app.mount("/evidence", StaticFiles(directory=EVIDENCE_DIR), name="evidence")


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                timestamp TEXT,
                camera_id TEXT,
                track_id INTEGER,
                seat_id TEXT,
                category TEXT,
                behavior TEXT,
                confidence REAL,
                evidence_path TEXT,
                clip_path TEXT,
                status TEXT DEFAULT 'Pending'
            )
        """)


init_db()


class EventIn(BaseModel):
    event_id: str
    timestamp: str
    camera_id: str
    track_id: int
    seat_id: Optional[str] = None
    category: Optional[str] = None  # "head" or "body"
    behavior: str
    confidence: float
    evidence_path: Optional[str] = None
    clip_path: Optional[str] = None
    video_time_s: Optional[float] = None  # accepted but not stored


class StatusIn(BaseModel):
    status: str


@app.post("/events")
def add_event(event: EventIn):
    with connect() as db:
        db.execute(
            "INSERT OR REPLACE INTO events (event_id, timestamp, camera_id, track_id, seat_id, "
            "category, behavior, confidence, evidence_path, clip_path) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (event.event_id, event.timestamp, event.camera_id, event.track_id, event.seat_id,
             event.category, event.behavior, event.confidence, event.evidence_path, event.clip_path),
        )
    return {"ok": True}


@app.get("/events")
def list_events(status: Optional[str] = None):
    query, params = "SELECT * FROM events", ()
    if status:
        query += " WHERE status = ?"
        params = (status,)
    query += " ORDER BY timestamp DESC"
    with connect() as db:
        return [dict(row) for row in db.execute(query, params).fetchall()]


@app.patch("/events/{event_id}/status")
def set_status(event_id: str, body: StatusIn):
    if body.status not in VALID_STATUSES:
        raise HTTPException(400, f"status must be one of {sorted(VALID_STATUSES)}")
    with connect() as db:
        cursor = db.execute("UPDATE events SET status = ? WHERE event_id = ?", (body.status, event_id))
    if cursor.rowcount == 0:
        raise HTTPException(404, "event not found")
    return {"ok": True}
