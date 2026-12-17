from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from timeutil import to_utc

# Edit this list to match the names Loren's pipeline emits.
BehaviorType = Literal["repeated_head_turning", "sustained_lateral_leaning"]
ReviewStatus = Literal["Pending", "Reviewed", "Dismissed"]
CameraState = Literal["online", "offline"]
# Same label names as Loren's head and body classifiers (model/src).
HeadLabel = Literal[
    "head_left", "head_right", "head_behind", "head_forward_peek", "normal",
]
BodyLabel = Literal["arm_extended", "lean", "normal"]


# SQLite returns naive datetimes. In API responses always send aware UTC
# (e.g. 2026-12-06T08:01:13Z) so the mobile app never guesses the timezone.
UTCDatetime = Annotated[datetime, AfterValidator(to_utc)]


class Strict(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


# ---------- Sessions / cameras ----------

class SessionCreate(Strict):
    session_name: str = Field(min_length=1, max_length=100)


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    session_name: str
    status: str
    started_at: UTCDatetime | None
    ended_at: UTCDatetime | None


class CameraCreate(Strict):
    camera_name: str = Field(min_length=1, max_length=100)
    status: CameraState = "offline"


class CameraStatusUpdate(BaseModel):
    status: CameraState


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    camera_name: str
    status: str
    last_seen: UTCDatetime | None


# ---------- Tracking ingestion ----------

def check_box(v: list[float]) -> list[float]:
    """box = [x1, y1, x2, y2] in pixels, the same as Loren's pipeline."""
    x1, y1, x2, y2 = v
    if min(v) < 0 or x2 <= x1 or y2 <= y1:
        raise ValueError("box must be [x1, y1, x2, y2] with x2 > x1 and y2 > y1")
    return v


Box = Annotated[list[float], Field(min_length=4, max_length=4), AfterValidator(check_box)]


class TrackObservation(BaseModel):
    track_id: int = Field(ge=0)  # temporary, unique per camera only
    box: Box
    person_confidence: float | None = Field(default=None, ge=0, le=1)  # YOLO person score only
    # Per-frame output of Loren's two classifiers. All optional: None means
    # "not reliable / not available" and must never be treated as suspicious.
    head: HeadLabel | None = None
    body: BodyLabel | None = None
    head_yaw: float | None = Field(default=None, ge=-180, le=180)  # degrees
    torso_tilt: float | None = Field(default=None, ge=-90, le=90)  # degrees


class DetectionBatch(BaseModel):
    """All tracked people in ONE frame from ONE camera."""

    session_id: int = Field(gt=0)
    camera_id: int = Field(gt=0)
    timestamp: datetime
    tracks: list[TrackObservation] = Field(max_length=200)

    @model_validator(mode="after")
    def unique_track_ids(self):
        ids = [t.track_id for t in self.tracks]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate track_id in the same frame")
        return self


class DetectionAck(BaseModel):
    received: int
    new_tracks: int


class CameraCount(BaseModel):
    session_id: int
    camera_id: int
    camera_name: str
    active_tracks: int
    total_tracks_seen: int
    window_seconds: int
    note: str = (
        "Per-camera count only. Not a unique classroom count; "
        "cameras are never merged."
    )


# ---------- Incidents ----------

def check_evidence_path(v: str | None) -> str | None:
    if v is None:
        return v
    v = v.strip().replace("\\", "/")
    p = PurePosixPath(v)
    if not v or p.is_absolute() or ".." in p.parts or ":" in v:
        raise ValueError(
            "evidence_path must be a relative path inside evidence storage"
        )
    return v


class IncidentCreate(Strict):
    session_id: int = Field(gt=0)
    camera_id: int = Field(gt=0)
    track_id: int | None = Field(default=None, ge=0)
    behavior_type: BehaviorType
    start_ts: datetime | None = None
    end_ts: datetime | None = None
    evidence_path: str | None = Field(default=None, max_length=500)

    _evidence = field_validator("evidence_path")(check_evidence_path)

    @model_validator(mode="after")
    def check_times(self):
        if self.start_ts and self.end_ts:
            if to_utc(self.end_ts) < to_utc(self.start_ts):
                raise ValueError("end_ts cannot be earlier than start_ts")
        return self


class IncidentExtend(BaseModel):
    end_ts: datetime


class IncidentReviewUpdate(BaseModel):
    review_status: Literal["Reviewed", "Dismissed"]


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    session_id: int
    camera_id: int
    camera_name: str
    track_id: int | None
    behavior_type: str
    start_ts: UTCDatetime
    end_ts: UTCDatetime | None
    review_status: ReviewStatus
    reviewed_at: UTCDatetime | None
    evidence_path: str | None
    evidence_available: bool  # GET /incidents/{id}/evidence works when True


# ---------- Auth ----------

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
