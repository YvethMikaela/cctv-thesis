"""Overlapping cameras: one alert for the same seat, behavior and moment.

When two cameras see the same student, both pipelines report the behavior
and the server would make two incidents. Here the second one is attached to
the first ("merged_into"), so the professor sees and reviews ONE alert.

Nothing is deleted: every camera keeps its own incident record and its own
evidence image. The first incident (the "primary") lists the others in
`also_seen_by`.

Two incidents are the same alert when ALL of these hold:
  - same monitoring session
  - same behavior_type
  - same seat_id, and it is not null (no seat = never merged)
  - different cameras
  - their times overlap, allowing COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS
    (default 10 s) of difference; 0 turns merging off

This only works if every camera's seat map uses the SAME seat numbering for
the room (the same physical seat is "R2-C3" on both cameras). Calibrate the
seat_map corners of each camera with that in mind.
"""
import os
from datetime import timedelta

from sqlalchemy.orm import Session

from models import Incident
from timeutil import to_utc

DEFAULT_MERGE_SECONDS = 10.0


def merge_window_seconds() -> float:
    raw = os.getenv("COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS")
    if raw is None:
        return DEFAULT_MERGE_SECONDS
    value = float(raw)
    if value < 0:
        raise ValueError("COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS must be 0 or more")
    return value


def _span(incident: Incident):
    start = to_utc(incident.start_ts)
    return start, to_utc(incident.end_ts) if incident.end_ts else start


def find_primary(db: Session, incident: Incident,
                 window_seconds: float | None = None) -> Incident | None:
    """The earliest primary incident from ANOTHER camera that is the same
    alert as `incident`, or None."""
    window = merge_window_seconds() if window_seconds is None else window_seconds
    if window <= 0 or not incident.seat_id:
        return None
    start, end = _span(incident)
    gap = timedelta(seconds=window)
    candidates = (
        db.query(Incident)
        .filter(Incident.session_id == incident.session_id,
                Incident.behavior_type == incident.behavior_type,
                Incident.seat_id == incident.seat_id,
                Incident.camera_id != incident.camera_id,
                Incident.merged_into.is_(None))
        .order_by(Incident.start_ts, Incident.id)
        .all()
    )
    for other in candidates:
        if other.id == incident.id:
            continue
        other_start, other_end = _span(other)
        if start <= other_end + gap and end >= other_start - gap:
            return other
    return None


def attach_if_same_alert(db: Session, incident: Incident) -> Incident | None:
    """Call for a NEW incident (after db.flush()). If another camera already
    reported the same alert, attach this one to it and return the primary."""
    primary = find_primary(db, incident)
    if primary is None:
        return None
    incident.merged_into = primary.id
    # The group has one decision: a professor who already reviewed the
    # alert does not have to review the second camera's copy again.
    incident.review_status = primary.review_status
    incident.reviewed_at = primary.reviewed_at
    incident.reviewed_by = primary.reviewed_by
    incident.review_note = primary.review_note
    stretch_primary(db, incident, primary)
    return primary


def stretch_primary(db: Session, incident: Incident,
                    primary: Incident | None = None) -> None:
    """Keep the primary's end time as late as the latest camera's."""
    if incident.merged_into is None:
        return
    primary = primary or db.get(Incident, incident.merged_into)
    if primary is None or incident.end_ts is None:
        return
    if primary.end_ts is None or to_utc(incident.end_ts) > to_utc(primary.end_ts):
        primary.end_ts = incident.end_ts


def group_of(db: Session, incident: Incident) -> list[Incident]:
    """The primary and every incident merged into it."""
    primary = (db.get(Incident, incident.merged_into)
               if incident.merged_into is not None else incident)
    members = (db.query(Incident)
               .filter(Incident.merged_into == primary.id)
               .order_by(Incident.id).all())
    return [primary, *members]


def shown_incident(db: Session, incident: Incident) -> Incident:
    """The incident the app shows for this one: its primary if merged."""
    if incident.merged_into is None:
        return incident
    return db.get(Incident, incident.merged_into) or incident
