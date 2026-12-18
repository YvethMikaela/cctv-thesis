"""Accept alerts in the format the AI pipeline in model/ already sends.

model/src/pipeline.py posts one JSON object per alert to POST /events:

    {"event_id": "<uuid>", "timestamp": "2026-12-18T14:03:07",
     "video_time_s": 12.5, "camera_id": "CAM01", "track_id": 3,
     "seat_id": null, "category": "head", "behavior": "head_left",
     "confidence": 0.87, "evidence_path": "evidence\\..._id3_head_left.jpg",
     "clip_path": "evidence\\..._id3_head_left.mp4"}

This module translates that into the backend's own records:

- camera_id (text)  -> the camera with that name (registered on first use)
- session           -> the running monitoring session (none running: 409)
- track_id          -> the per-camera track (created if new)
- behavior          -> incident behavior_type, kept as the pipeline's label
- seat_id           -> stored on the incident ("R3-C4"); seats come from each
                       camera's own seat map, so the same seat ID on two
                       cameras is not merged
- timestamp         -> no timezone means the PC's local time (the pipeline
                       runs on the same PC), stored as UTC
- evidence_path     -> the JPEG is copied into protected storage
- event_id          -> stored, so a repeated post makes no second incident

Dropped on purpose: confidence (per the adviser, it must not look like a
probability of cheating). clip_path is not used: evidence is a single JPEG.
"""
import logging
import os
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from evidence import MAX_EVIDENCE_BYTES, is_jpeg
from schemas import SeatId
from timeutil import to_utc

log = logging.getLogger("comproctor.pipeline_events")

# Labels the pipeline's classifiers can raise an alert for ("normal" never
# fires an alert).
PipelineBehavior = Literal[
    "head_left", "head_right", "head_behind", "head_forward_peek",
    "lean", "arm_extended",
]

_DEFAULT_PIPELINE_EVIDENCE = (
    Path(__file__).resolve().parent.parent / "model" / "evidence"
)


class PipelineEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=100)
    timestamp: datetime
    camera_id: str = Field(min_length=1, max_length=100)
    track_id: int = Field(ge=0)
    behavior: PipelineBehavior
    evidence_path: str | None = Field(default=None, max_length=500)
    seat_id: SeatId | None = None   # e.g. "R3-C4"; null if no seat map
    # Accepted so the pipeline's payload validates, but not stored:
    category: str | None = None
    video_time_s: float | None = None
    confidence: float | None = None  # not shown as a cheating probability
    clip_path: str | None = None    # evidence is a single JPEG

    @field_validator("camera_id", "event_id")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be blank")
        return v


class EventAck(BaseModel):
    ok: bool = True
    action: Literal["created", "extended", "duplicate"]
    incident_id: int
    session_id: int
    camera_id: int
    has_evidence: bool


def event_time_utc(ts: datetime) -> datetime:
    """The pipeline sends local time without a timezone (datetime.now()).
    It runs on this same PC, so read it as this PC's local time."""
    if ts.tzinfo is None:
        ts = ts.astimezone()  # attach the PC's local timezone
    return to_utc(ts)


def pipeline_evidence_dir() -> Path:
    return Path(os.getenv(
        "COMPROCTOR_PIPELINE_EVIDENCE_DIR", _DEFAULT_PIPELINE_EVIDENCE
    )).resolve()


def read_pipeline_image(evidence_path: str | None) -> bytes | None:
    """Read the JPEG the pipeline saved, or None if it cannot be used.

    Only the file NAME is taken from the request, and the file is looked up
    in the pipeline's evidence folder, so a request can never make the
    backend read any other file on the PC.
    """
    if not evidence_path:
        return None
    # Windows paths use backslashes; PureWindowsPath splits both kinds
    name = PureWindowsPath(evidence_path).name
    if not name.lower().endswith((".jpg", ".jpeg")):
        return None
    path = pipeline_evidence_dir() / name
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_EVIDENCE_BYTES + 1)
    except OSError:
        log.warning("Evidence image not found: %s", path)
        return None
    if len(data) > MAX_EVIDENCE_BYTES or not is_jpeg(data):
        log.warning("Evidence image rejected (not JPEG or over 2 MB): %s", path)
        return None
    return data
