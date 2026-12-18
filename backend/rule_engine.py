"""Runs the behavior rules (behavior_rules.py) inside the server.

The AI pipeline sends per-frame pose labels in POST /detections. The server
feeds them to the rules, one rolling state per (session, camera, track),
and turns rule hits into incidents (see record_rule_event).

So the split of work is:
    pipeline (model/)  -> "what is this student doing right now?" (labels)
    backend            -> "when does that become a possible risk behavior?"

State is kept in memory. It is lost when the server restarts, which only
means a behavior in progress at that moment starts counting again.
"""
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from behavior_rules import (
    BehaviorAnalyzer,
    BehaviorEvent,
    RuleConfig,
    rule_config_from_env,
)
from models import Incident
from timeutil import to_utc


class RuleEngine:
    def __init__(self, config: RuleConfig | None = None):
        self._lock = threading.Lock()  # two cameras post at the same time
        self.reset(config)

    def reset(self, config: RuleConfig | None = None) -> None:
        with self._lock:
            self.config = config or rule_config_from_env()
            self._analyzer = BehaviorAnalyzer(self.config)

    def observe(self, session_id: int, camera_id: int, track_id: int,
                ts: float, label) -> list[BehaviorEvent]:
        """`label`: one label, several labels of the same frame, or None."""
        with self._lock:
            return self._analyzer.observe(
                session_id, camera_id, track_id, ts, label)

    def forget_session(self, session_id: int) -> None:
        with self._lock:
            self._analyzer.forget_session(session_id)


engine = RuleEngine()


def _utc(epoch_seconds: float) -> datetime:
    return datetime.fromtimestamp(epoch_seconds, timezone.utc)


def find_open_incident(db: Session, session_id: int, camera_id: int,
                       track_id: int, behavior_type: str,
                       start_ts: datetime, cooldown_seconds: float):
    """The latest incident of this student and behavior on this camera, if
    `start_ts` is still within the cooldown after it ended."""
    last = (
        db.query(Incident)
        .filter(Incident.session_id == session_id,
                Incident.camera_id == camera_id,
                Incident.track_id == track_id,
                Incident.behavior_type == behavior_type)
        .order_by(Incident.start_ts.desc(), Incident.id.desc())
        .first()
    )
    if last is None:
        return None
    last_end = to_utc(last.end_ts or last.start_ts)
    if to_utc(start_ts) <= last_end + timedelta(seconds=cooldown_seconds):
        return last
    return None


def record_rule_event(db: Session, session_id: int, camera_id: int,
                      track_id: int, seat_id: str | None,
                      event: BehaviorEvent, cooldown_seconds: float):
    """Create a new incident for a rule hit, or extend the open one.

    Returns (incident, "created" | "extended"). Does not commit.
    """
    start, end = _utc(event.start_ts), _utc(event.end_ts)
    incident = find_open_incident(db, session_id, camera_id, track_id,
                                  event.behavior_type, start, cooldown_seconds)
    if incident is not None:
        if incident.end_ts is None or end > to_utc(incident.end_ts):
            incident.end_ts = end
        if incident.seat_id is None and seat_id:
            incident.seat_id = seat_id
        return incident, "extended"

    incident = Incident(
        session_id=session_id, camera_id=camera_id, track_id=track_id,
        seat_id=seat_id, behavior_type=event.behavior_type,
        start_ts=start, end_ts=end, review_status="Pending",
    )
    db.add(incident)
    db.flush()  # assigns incident.id so the pipeline can upload evidence
    return incident, "created"
