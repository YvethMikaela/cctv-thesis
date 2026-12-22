"""Protected evidence storage.

Images are saved as files in a folder that is NOT served publicly. The only
way to read one is GET /incidents/{id}/evidence with a professor token. The
database keeps just the relative path.

Settings (environment variables, read on every call):

    COMPROCTOR_EVIDENCE_DIR             storage folder (default ./evidence_store)
    COMPROCTOR_EVIDENCE_RETENTION_DAYS  days to keep images after the session
                                        ends (default 30)
"""
import os
from datetime import timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from models import Incident, MonitoringSession
from timeutil import to_utc

MAX_EVIDENCE_BYTES = 2 * 1024 * 1024  # 2 MB
JPEG_MAGIC = b"\xff\xd8\xff"
DEFAULT_RETENTION_DAYS = 30


def evidence_root() -> Path:
    root = Path(os.getenv("COMPROCTOR_EVIDENCE_DIR", "evidence_store"))
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def retention_days() -> int:
    return int(os.getenv(
        "COMPROCTOR_EVIDENCE_RETENTION_DAYS", DEFAULT_RETENTION_DAYS
    ))


def resolve_inside_root(relative_path: str) -> Path:
    """Turn a stored relative path into an absolute one, refusing anything
    that would land outside the evidence folder."""
    root = evidence_root()
    full = (root / relative_path).resolve()
    if not full.is_relative_to(root):
        raise ValueError("evidence path escapes the evidence folder")
    return full


def is_jpeg(data: bytes) -> bool:
    return data.startswith(JPEG_MAGIC)


def save_evidence(relative_path: str, data: bytes) -> None:
    full = resolve_inside_root(relative_path)
    full.parent.mkdir(parents=True, exist_ok=True)
    tmp = full.with_suffix(full.suffix + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, full)  # atomic: never a half-written image


def delete_evidence_file(relative_path: str) -> None:
    try:
        resolve_inside_root(relative_path).unlink(missing_ok=True)
    except ValueError:
        pass


def purge_expired_evidence(db: Session, days: int | None = None) -> int:
    """Delete image files of sessions that ended more than `days` ago.

    The incident rows stay (they are needed for reports); only the image is
    removed and evidence_deleted_at is set. Returns how many were deleted.
    """
    days = retention_days() if days is None else days
    cutoff = to_utc() - timedelta(days=days)
    rows = (
        db.query(Incident)
        .join(MonitoringSession, Incident.session_id == MonitoringSession.id)
        .filter(
            Incident.evidence_uploaded.is_(True),
            Incident.evidence_deleted_at.is_(None),
            MonitoringSession.ended_at.is_not(None),
            MonitoringSession.ended_at < cutoff,
        )
        .all()
    )
    now = to_utc()
    for incident in rows:
        delete_evidence_file(incident.evidence_path)
        incident.evidence_deleted_at = now
    db.commit()
    return len(rows)
