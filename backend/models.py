from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base
from timeutil import to_utc


class User(Base):
    """Professor account. Accounts are made with create_user.py, not via the
    API (there is no public sign-up)."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, nullable=False, unique=True, index=True)
    password_hash = Column(String, nullable=False)  # PBKDF2, never plain text
    full_name = Column(String, nullable=True)
    role = Column(String, default="professor", nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=to_utc, nullable=False)


class MonitoringSession(Base):
    __tablename__ = "monitoring_sessions"

    id = Column(Integer, primary_key=True, index=True)
    session_name = Column(String, nullable=False)
    status = Column(String, default="stopped", nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    started_by = Column(Integer, ForeignKey("users.id"), nullable=True)


class CameraStatus(Base):
    __tablename__ = "camera_status"

    id = Column(Integer, primary_key=True, index=True)
    camera_name = Column(String, nullable=False, unique=True)
    status = Column(String, default="offline", nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=True)
    # Last regular signal from the pipeline (detections or a status report).
    # Alerts from POST /events do not count. The watchdog only watches
    # cameras that have sent at least one heartbeat.
    last_heartbeat = Column(DateTime(timezone=True), nullable=True)
    # When the server last received a frame batch (POST /detections) from
    # this camera. Status reports do not change it, so the app can tell when
    # frames stop arriving.
    last_frame_at = Column(DateTime(timezone=True), nullable=True)


class Track(Base):
    """One temporary tracker ID, unique only within (session, camera).

    The same track_id on two cameras is two different rows. No cross-camera
    identity matching is done anywhere.
    """

    __tablename__ = "tracks"
    __table_args__ = (
        UniqueConstraint(
            "session_id", "camera_id", "track_id",
            name="uq_track_per_session_camera",
        ),
    )

    id = Column(Integer, primary_key=True)
    session_id = Column(
        Integer, ForeignKey("monitoring_sessions.id"),
        nullable=False, index=True,
    )
    camera_id = Column(
        Integer, ForeignKey("camera_status.id"),
        nullable=False, index=True,
    )
    track_id = Column(Integer, nullable=False)  # temporary, per camera
    first_seen = Column(DateTime(timezone=True), nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=False)
    last_bbox = Column(JSON, nullable=True)
    # YOLO person-detection confidence ONLY. Not a cheating probability.
    last_person_confidence = Column(Float, nullable=True)
    last_pose_label = Column(String, nullable=True)
    last_head_yaw = Column(Float, nullable=True)
    last_torso_tilt = Column(Float, nullable=True)
    last_seat_id = Column(String, nullable=True)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(
            "review_status IN ('Pending', 'Reviewed', 'Dismissed')",
            name="ck_incident_review_status",
        ),
        Index("ix_incidents_external_id", "external_id", unique=True),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        Integer, ForeignKey("monitoring_sessions.id"),
        nullable=False, index=True,
    )
    camera_id = Column(
        Integer, ForeignKey("camera_status.id"),
        nullable=False, index=True,
    )
    # Temporary per-camera tracker ID (no FK: Track is keyed per session+camera)
    track_id = Column(Integer, nullable=True)
    # Seat from the pipeline's seat map for THIS camera, e.g. "R3-C4".
    # Null when the camera has no seat map or the student is outside it.
    seat_id = Column(String, nullable=True)
    behavior_type = Column(String, nullable=False)
    start_ts = Column(DateTime(timezone=True), default=to_utc, nullable=False)
    end_ts = Column(DateTime(timezone=True), nullable=True)
    review_status = Column(String, default="Pending", nullable=False)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    # Professor's own note on the review (why it was dismissed, etc.)
    review_note = Column(Text, nullable=True)
    # Relative path inside protected evidence storage, never the image itself
    evidence_path = Column(String, nullable=True)
    # True once the image file is actually stored (not just a planned path)
    evidence_uploaded = Column(Boolean, default=False, nullable=False)
    # Set when the image file is removed under the retention policy
    evidence_deleted_at = Column(DateTime(timezone=True), nullable=True)
    # event_id sent by the AI pipeline (POST /events), so a repeated post of
    # the same event never makes a second incident
    external_id = Column(String, nullable=True)
    # Overlapping cameras (cross_camera.py): set when another camera already
    # reported the same alert (same seat, behavior and moment). This record
    # and its evidence are kept; the app shows the incident it points to.
    merged_into = Column(Integer, ForeignKey("incidents.id"), nullable=True)

    camera = relationship("CameraStatus", lazy="joined")
    # Incidents from other cameras merged into this one
    members = relationship("Incident", lazy="selectin", order_by="Incident.id")

    @property
    def also_seen_by(self) -> list["Incident"]:
        return list(self.members)

    @property
    def camera_name(self) -> str:
        return self.camera.camera_name

    @property
    def has_evidence(self) -> bool:
        """True only if an image was uploaded and not yet purged."""
        return self.evidence_uploaded and self.evidence_deleted_at is None
