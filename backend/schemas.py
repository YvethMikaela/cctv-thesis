from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AliasChoices,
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
PoseLabel = Literal[
    "head_left", "head_right", "head_behind", "head_forward_peek",
    "arm_extended", "lean", "normal",
]
# The AI pipeline's two classifiers, sent separately (instead of pose_label)
# so a student can turn their head and lean in the same frame.
HeadLabel = Literal[
    "head_left", "head_right", "head_behind", "head_forward_peek", "normal",
]
BodyLabel = Literal["lean", "arm_extended", "normal"]


# Seat label from the pipeline's seat map, e.g. "R3-C4" (row 3, column 4).
SeatId = Annotated[str, Field(min_length=1, max_length=20,
                              pattern=r"^[A-Za-z0-9-]+$")]


# SQLite returns naive datetimes. In API responses always send aware UTC
# (e.g. 2026-12-06T08:01:13Z) so the mobile app never guesses the timezone.
UTCDatetime = Annotated[datetime, AfterValidator(to_utc)]


class Strict(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


# ---------- Auth ----------

class LoginRequest(Strict):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    full_name: str | None
    role: str


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut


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
    started_by: int | None = None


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
    # Last frame batch received from this camera (POST /detections). Stops
    # moving when the camera's frames stop, even before the watchdog marks
    # it offline.
    last_frame_at: UTCDatetime | None = None


# ---------- Tracking ingestion ----------

class BBox(BaseModel):
    x1: float = Field(ge=0)
    y1: float = Field(ge=0)
    x2: float = Field(ge=0)
    y2: float = Field(ge=0)

    @model_validator(mode="after")
    def check_order(self):
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("bbox must satisfy x2 > x1 and y2 > y1")
        return self


class TrackObservation(BaseModel):
    track_id: int = Field(ge=0)  # temporary, unique per camera only
    bbox: BBox
    # YOLO person score only. Optional: not used by the rules or counts.
    # Also accepted as "score", the name model/src/backend_client.py uses.
    person_confidence: float | None = Field(
        default=None, ge=0, le=1,
        validation_alias=AliasChoices("person_confidence", "score"))
    # Per-frame pose output from the AI pipeline. All optional: None means
    # "not reliable / not available" and must never be treated as suspicious.
    # Send EITHER pose_label (one label) OR head_label + body_label.
    pose_label: PoseLabel | None = None
    head_label: HeadLabel | None = None
    body_label: BodyLabel | None = None
    head_yaw: float | None = Field(default=None, ge=-180, le=180)  # degrees
    torso_tilt: float | None = Field(default=None, ge=-90, le=90)  # degrees
    seat_id: SeatId | None = None  # from this camera's seat map, e.g. "R3-C4"

    @model_validator(mode="after")
    def one_label_style(self):
        if self.pose_label is not None and (
            self.head_label is not None or self.body_label is not None
        ):
            raise ValueError(
                "send either pose_label or head_label/body_label, not both")
        return self

    def labels(self) -> tuple[str, ...]:
        """Every label reported for this student in this frame."""
        return tuple(label for label in
                     (self.pose_label, self.head_label, self.body_label)
                     if label is not None)


class DetectionBatch(BaseModel):
    """All tracked people in ONE frame from ONE camera."""

    session_id: int = Field(gt=0)
    camera_id: int = Field(gt=0)
    frame_ts: datetime
    tracks: list[TrackObservation] = Field(max_length=200)

    @model_validator(mode="after")
    def unique_track_ids(self):
        ids = [t.track_id for t in self.tracks]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate track_id in the same frame")
        return self


class RuleIncident(BaseModel):
    """An incident the behavior rules created or extended from this batch.
    The pipeline uploads the evidence frame for "created" ones."""
    incident_id: int
    track_id: int
    behavior_type: str
    action: Literal["created", "extended"]
    # Set when another camera already reported the same alert (cross_camera.py)
    merged_into: int | None = None


class DetectionAck(BaseModel):
    received: int
    new_tracks: int
    incidents: list[RuleIncident] = []


class RulesOut(BaseModel):
    """The thresholds the server is using right now."""
    turn_labels: list[str]
    min_turn_seconds: float
    turn_repetitions: int
    turn_window_seconds: float
    lean_label: str
    min_lean_seconds: float
    gap_tolerance_seconds: float
    incident_cooldown_seconds: float
    # Overlapping cameras: same seat and behavior within this many seconds
    # is one alert (0 = never merged)
    cross_camera_merge_seconds: float = 0.0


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

def _check_evidence_path(v: str | None) -> str | None:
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
    seat_id: SeatId | None = None
    behavior_type: BehaviorType
    start_ts: datetime | None = None
    end_ts: datetime | None = None
    evidence_path: str | None = Field(default=None, max_length=500)

    _evidence = field_validator("evidence_path")(_check_evidence_path)

    @model_validator(mode="after")
    def check_times(self):
        if self.start_ts and self.end_ts:
            if to_utc(self.end_ts) < to_utc(self.start_ts):
                raise ValueError("end_ts cannot be earlier than start_ts")
        return self


class IncidentExtend(BaseModel):
    end_ts: datetime


class IncidentReviewUpdate(BaseModel):
    # "Pending" undoes an earlier decision: reviewed_at and reviewed_by are
    # cleared, the note is kept.
    review_status: ReviewStatus
    # The professor's own note. Leave the field out to keep the saved note;
    # send "" or null to clear it.
    review_note: str | None = Field(default=None, max_length=2000)


class SeenBy(BaseModel):
    """Another camera's record of the same alert (overlapping cameras)."""
    model_config = ConfigDict(from_attributes=True)
    incident_id: int = Field(validation_alias="id")
    camera_id: int
    camera_name: str
    track_id: int | None
    has_evidence: bool = False


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    session_id: int
    camera_id: int
    camera_name: str
    track_id: int | None
    seat_id: str | None = None
    behavior_type: str
    start_ts: UTCDatetime
    end_ts: UTCDatetime | None
    review_status: ReviewStatus
    reviewed_at: UTCDatetime | None
    reviewed_by: int | None = None
    review_note: str | None = None
    evidence_path: str | None
    # True only if the image is stored and not yet purged. The app fetches it
    # from GET /incidents/{id}/evidence, never from evidence_path directly.
    has_evidence: bool = False
    evidence_deleted_at: UTCDatetime | None = None
    # Overlapping cameras: this record was merged into another incident
    # (null for the alert the app shows), and the other cameras' records of
    # the alert this one is the primary of.
    merged_into: int | None = None
    also_seen_by: list[SeenBy] = []


class PurgeResult(BaseModel):
    deleted: int
    retention_days: int
