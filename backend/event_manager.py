"""Week 7: Event Manager.

Sits between the behavior rules (behavior_rules.py) and the API. It decides
whether a rule hit becomes a NEW incident, EXTENDS the incident already open
for the same continuous behavior, or is ignored. This stops one continuous
movement from creating many alerts.

One "event" = one person (track) on one camera doing one behavior type.
Start/end: an incident starts when the rule first fires and its end_ts grows
while the behavior keeps firing within the cooldown. A rule hit that arrives
after the cooldown is a new incident.

Pure Python (no FastAPI / DB). Timestamps are float epoch seconds, same as
behavior_rules.py. The cooldown is a first-draft number: calibrate it later.
"""
from dataclasses import dataclass
from typing import Callable, Literal

from behavior_rules import BehaviorEvent

DEFAULT_COOLDOWN_SECONDS = 30.0


@dataclass(frozen=True)
class EventManagerConfig:
    # A new hit within this many seconds after the last end of the same
    # (session, camera, track, behavior) belongs to the same incident.
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS


@dataclass
class EventDecision:
    action: Literal["create", "extend", "ignore"]
    session_id: int
    camera_id: int
    track_id: int
    behavior_type: str
    start_ts: float
    end_ts: float
    incident_id: int | None = None      # set for "extend"
    evidence_path: str | None = None    # set for "create"
    reason: str = ""


@dataclass
class _Active:
    start_ts: float
    end_ts: float
    incident_id: int | None = None


def make_evidence_path(
    session_id: int, camera_id: int, track_id: int,
    behavior_type: str, start_ts: float,
) -> str:
    """Relative path inside the protected evidence/ folder. The backend owns
    this naming so clients cannot choose arbitrary paths."""
    return (
        f"session{session_id}/camera{camera_id}/"
        f"track{track_id}_{behavior_type}_{int(start_ts)}.jpg"
    )


class EventManager:
    """capture_evidence(session_id, camera_id, track_id, event, relative_path)
    is an optional hook. The AI pipeline passes a function that saves the
    annotated image (plus the frames before the alert) to evidence/<path>."""

    def __init__(
        self,
        config: EventManagerConfig | None = None,
        capture_evidence: Callable | None = None,
    ):
        self.config = config or EventManagerConfig()
        self.capture_evidence = capture_evidence
        self._active: dict[tuple, _Active] = {}

    @staticmethod
    def _key(session_id, camera_id, track_id, behavior_type):
        # Camera is part of the key: track 1 on camera A != track 1 on camera B.
        return (session_id, camera_id, track_id, behavior_type)

    def handle(
        self, session_id: int, camera_id: int, track_id: int,
        event: BehaviorEvent,
    ) -> EventDecision:
        key = self._key(session_id, camera_id, track_id, event.behavior_type)
        active = self._active.get(key)
        base = dict(
            session_id=session_id, camera_id=camera_id, track_id=track_id,
            behavior_type=event.behavior_type,
        )

        if active and event.start_ts <= active.end_ts + self.config.cooldown_seconds:
            # Same continuous behavior.
            new_end = max(active.end_ts, event.end_ts)
            active.end_ts = new_end
            if active.incident_id is None:
                return EventDecision(
                    "ignore", start_ts=active.start_ts, end_ts=new_end,
                    reason="incident id not recorded yet", **base,
                )
            return EventDecision(
                "extend", start_ts=active.start_ts, end_ts=new_end,
                incident_id=active.incident_id,
                reason="within cooldown of an open incident", **base,
            )

        # New incident.
        path = make_evidence_path(
            session_id, camera_id, track_id, event.behavior_type, event.start_ts
        )
        self._active[key] = _Active(event.start_ts, event.end_ts)
        if self.capture_evidence:
            self.capture_evidence(session_id, camera_id, track_id, event, path)
        return EventDecision(
            "create", start_ts=event.start_ts, end_ts=event.end_ts,
            evidence_path=path, reason="new incident", **base,
        )

    def record_incident_id(
        self, session_id: int, camera_id: int, track_id: int,
        behavior_type: str, incident_id: int,
    ) -> None:
        """Call after POST /incidents succeeds so later hits can extend it."""
        active = self._active.get(
            self._key(session_id, camera_id, track_id, behavior_type)
        )
        if active:
            active.incident_id = incident_id
