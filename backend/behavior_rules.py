"""Week 6: temporal behavior rules.

Input  : a stream of per-frame pose labels for ONE tracked person on ONE camera
         (head_left, head_right, head_behind, lean, normal, ...).
Output : possible-risk events. These are NOT proof of cheating; a professor
         reviews every incident.

Pure Python (no FastAPI / DB) so the rules are easy to test and calibrate.
Cooldown, incident IDs and evidence capture belong to the Week 7 Event Manager.

ALL NUMBERS BELOW ARE FIRST-DRAFT GUESSES. Calibrate them with labeled test
videos and normal-movement controls (Weeks 13-14).
"""
import os
from collections import deque
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RuleConfig:
    # --- repeated head turning ---
    turn_labels: frozenset = frozenset(
        {"head_left", "head_right", "head_behind"}
    )
    min_turn_seconds: float = 1.0      # one turn must last at least this long
    turn_repetitions: int = 3          # number of qualifying turns...
    turn_window_seconds: float = 60.0  # ...inside this time window
    # --- sustained lateral leaning ---
    lean_label: str = "lean"
    min_lean_seconds: float = 5.0      # continuous lean needed to flag
    # --- smoothing ---
    # Short dropouts (a missed frame, one "normal" blip) do not break a run.
    gap_tolerance_seconds: float = 0.5


# Environment variable -> RuleConfig field. Lets the thresholds be calibrated
# (Weeks 13-14) without editing code.
_ENV_SETTINGS = {
    "COMPROCTOR_RULE_MIN_TURN_SECONDS": "min_turn_seconds",
    "COMPROCTOR_RULE_TURN_REPETITIONS": "turn_repetitions",
    "COMPROCTOR_RULE_TURN_WINDOW_SECONDS": "turn_window_seconds",
    "COMPROCTOR_RULE_MIN_LEAN_SECONDS": "min_lean_seconds",
    "COMPROCTOR_RULE_GAP_TOLERANCE_SECONDS": "gap_tolerance_seconds",
}


def rule_config_from_env() -> RuleConfig:
    """RuleConfig with any thresholds overridden by environment variables."""
    defaults = RuleConfig()
    values = {}
    for env_name, field_name in _ENV_SETTINGS.items():
        raw = os.getenv(env_name)
        if raw is None:
            continue
        kind = type(getattr(defaults, field_name))
        value = kind(raw)
        if value <= 0:
            raise ValueError(f"{env_name} must be greater than 0")
        values[field_name] = value
    return RuleConfig(**values)


def _label_set(label) -> frozenset:
    """None, one label, or a collection of labels -> set of labels."""
    if label is None:
        return frozenset()
    if isinstance(label, str):
        return frozenset({label})
    return frozenset(item for item in label if item is not None)


@dataclass
class BehaviorEvent:
    behavior_type: str  # "repeated_head_turning" | "sustained_lateral_leaning"
    start_ts: float
    end_ts: float
    detail: str = ""


@dataclass
class _Run:
    label: str
    start: float
    last: float
    counted: bool = False  # already counted as a turn / already fired


@dataclass
class TrackBehaviorAnalyzer:
    """Rolling state for one person on one camera."""

    config: RuleConfig = field(default_factory=RuleConfig)
    _turn_run: _Run | None = None
    _lean_run: _Run | None = None
    _turns: deque = field(default_factory=deque)  # (start_ts, counted_at_ts)
    _last_ts: float | None = None

    def observe(self, ts: float, label) -> list[BehaviorEvent]:
        """Feed one observation.

        `label` is one label, or several labels seen in the same frame (for
        example the head classifier's "head_left" and the body classifier's
        "lean"), so a student can turn and lean at the same time.
        `None` means unreliable/no data and is never treated as suspicious.
        A frame older than one already seen (it arrived late over the
        network) is skipped."""
        cfg = self.config
        events: list[BehaviorEvent] = []
        if self._last_ts is not None and ts < self._last_ts:
            return events
        self._last_ts = ts
        labels = _label_set(label)
        turn_label = min(labels & cfg.turn_labels, default=None)

        # Close runs that have gone stale (gap longer than the tolerance).
        if self._turn_run and ts - self._turn_run.last > cfg.gap_tolerance_seconds:
            self._turn_run = None
        if self._lean_run and ts - self._lean_run.last > cfg.gap_tolerance_seconds:
            self._lean_run = None

        # ---- repeated head turning ----
        if turn_label is not None:
            run = self._turn_run
            if run is None or run.label != turn_label:
                run = self._turn_run = _Run(turn_label, ts, ts)
            else:
                run.last = ts
            if not run.counted and run.last - run.start >= cfg.min_turn_seconds:
                run.counted = True
                self._turns.append((run.start, ts))
                events.extend(self._check_repeated_turns(ts))

        # ---- sustained lateral leaning ----
        if cfg.lean_label in labels:
            run = self._lean_run
            if run is None:
                run = self._lean_run = _Run(cfg.lean_label, ts, ts)
            else:
                run.last = ts
            if not run.counted and run.last - run.start >= cfg.min_lean_seconds:
                run.counted = True  # fire once per continuous lean
                events.append(
                    BehaviorEvent(
                        "sustained_lateral_leaning", run.start, ts,
                        f"lean held >= {cfg.min_lean_seconds}s",
                    )
                )

        return events

    def _check_repeated_turns(self, now: float) -> list[BehaviorEvent]:
        cfg = self.config
        while self._turns and now - self._turns[0][1] > cfg.turn_window_seconds:
            self._turns.popleft()
        if len(self._turns) >= cfg.turn_repetitions:
            first_start = self._turns[0][0]
            n = len(self._turns)
            self._turns.clear()  # reset so the same turns are not reused
            return [
                BehaviorEvent(
                    "repeated_head_turning", first_start, now,
                    f"{n} turns within {cfg.turn_window_seconds:.0f}s",
                )
            ]
        return []


class BehaviorAnalyzer:
    """One TrackBehaviorAnalyzer per (session, camera, track).

    Keyed by camera so the same tracker ID on two cameras is never mixed.
    """

    def __init__(self, config: RuleConfig | None = None):
        self.config = config or RuleConfig()
        self._by_track: dict[tuple[int, int, int], TrackBehaviorAnalyzer] = {}

    def observe(
        self, session_id: int, camera_id: int, track_id: int,
        ts: float, label,
    ) -> list[BehaviorEvent]:
        key = (session_id, camera_id, track_id)
        analyzer = self._by_track.get(key)
        if analyzer is None:
            analyzer = self._by_track[key] = TrackBehaviorAnalyzer(self.config)
        return analyzer.observe(ts, label)

    def forget_session(self, session_id: int) -> None:
        """Drop the rolling state of a finished session."""
        for key in [k for k in self._by_track if k[0] == session_id]:
            del self._by_track[key]
