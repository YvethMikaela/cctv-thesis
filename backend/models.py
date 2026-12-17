from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from database import Base
from timeutil import to_utc


class MonitoringSession(Base):
    __tablename__ = "monitoring_sessions"

    id = Column(Integer, primary_key=True, index=True)
    session_name = Column(String, nullable=False)
    status = Column(String, default="stopped", nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)


class CameraStatus(Base):
    __tablename__ = "camera_status"

    id = Column(Integer, primary_key=True, index=True)
    camera_name = Column(String, nullable=False, unique=True)
    status = Column(String, default="offline", nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=True)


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
    last_box = Column(JSON, nullable=True)
    # YOLO person-detection confidence ONLY. Not a cheating probability.
    last_person_confidence = Column(Float, nullable=True)
    last_head = Column(String, nullable=True)
    last_body = Column(String, nullable=True)
    last_head_yaw = Column(Float, nullable=True)
    last_torso_tilt = Column(Float, nullable=True)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(
            "review_status IN ('Pending', 'Reviewed', 'Dismissed')",
            name="ck_incident_review_status",
        ),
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
    behavior_type = Column(String, nullable=False)
    start_ts = Column(DateTime(timezone=True), default=to_utc, nullable=False)
    end_ts = Column(DateTime(timezone=True), nullable=True)
    review_status = Column(String, default="Pending", nullable=False)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    # Relative path inside protected evidence storage, never the image itself
    evidence_path = Column(String, nullable=True)

    camera = relationship("CameraStatus", lazy="joined")

    @property
    def camera_name(self) -> str:
        return self.camera.camera_name

    @property
    def evidence_available(self) -> bool:
        """True only if the image file really exists in protected storage."""
        from evidence import resolve_evidence_path  # lazy: avoids import cycle
        path = resolve_evidence_path(self.evidence_path)
        return bool(path and path.is_file())


class User(Base):
    """Professor account. Created by an administrator with create_user.py."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String, nullable=False, unique=True, index=True)
    password_hash = Column(String, nullable=False)  # salted scrypt, never plain
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=to_utc, nullable=False)
