from behavior_rules import BehaviorEvent
from event_manager import EventManager, EventManagerConfig
from schemas import IncidentCreate

HEAD = "repeated_head_turning"
LEAN = "sustained_lateral_leaning"


def ev(start, end, behavior=HEAD):
    return BehaviorEvent(behavior, start, end)


def test_first_hit_creates_an_incident_with_a_safe_evidence_path():
    mgr = EventManager()
    d = mgr.handle(1, 1, 5, ev(100, 110))
    assert d.action == "create"
    # the generated path must pass the API's own path validation
    IncidentCreate(
        session_id=1, camera_id=1, track_id=5, behavior_type=HEAD,
        evidence_path=d.evidence_path,
    )


def test_hit_within_cooldown_extends_after_id_is_recorded():
    mgr = EventManager(EventManagerConfig(cooldown_seconds=30))
    mgr.handle(1, 1, 5, ev(100, 110))
    mgr.record_incident_id(1, 1, 5, HEAD, 42)
    d = mgr.handle(1, 1, 5, ev(125, 135))  # starts 15 s after last end
    assert d.action == "extend"
    assert d.incident_id == 42
    assert d.start_ts == 100 and d.end_ts == 135


def test_hit_before_id_is_known_is_ignored_not_duplicated():
    mgr = EventManager()
    mgr.handle(1, 1, 5, ev(100, 110))
    d = mgr.handle(1, 1, 5, ev(115, 120))
    assert d.action == "ignore"


def test_hit_after_cooldown_creates_a_new_incident():
    mgr = EventManager(EventManagerConfig(cooldown_seconds=30))
    mgr.handle(1, 1, 5, ev(100, 110))
    mgr.record_incident_id(1, 1, 5, HEAD, 42)
    d = mgr.handle(1, 1, 5, ev(200, 210))  # 90 s later
    assert d.action == "create"


def test_cooldown_extends_with_the_incident():
    mgr = EventManager(EventManagerConfig(cooldown_seconds=30))
    mgr.handle(1, 1, 5, ev(100, 110))
    mgr.record_incident_id(1, 1, 5, HEAD, 42)
    mgr.handle(1, 1, 5, ev(125, 150))       # extends end to 150
    d = mgr.handle(1, 1, 5, ev(170, 175))   # 20 s after 150: still same
    assert d.action == "extend" and d.end_ts == 175


def test_same_track_id_on_two_cameras_is_independent():
    mgr = EventManager()
    a = mgr.handle(1, 1, 5, ev(100, 110))
    b = mgr.handle(1, 2, 5, ev(101, 111))
    assert a.action == "create" and b.action == "create"


def test_different_behaviors_are_independent():
    mgr = EventManager()
    a = mgr.handle(1, 1, 5, ev(100, 110, HEAD))
    b = mgr.handle(1, 1, 5, ev(101, 111, LEAN))
    assert a.action == "create" and b.action == "create"


def test_evidence_hook_is_called_once_per_new_incident():
    calls = []
    mgr = EventManager(
        capture_evidence=lambda *args: calls.append(args)
    )
    mgr.handle(1, 1, 5, ev(100, 110))
    mgr.record_incident_id(1, 1, 5, HEAD, 1)
    mgr.handle(1, 1, 5, ev(120, 130))   # extend: no new capture
    assert len(calls) == 1
    assert calls[0][-1].endswith(".jpg")
