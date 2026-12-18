from behavior_rules import BehaviorAnalyzer, RuleConfig, TrackBehaviorAnalyzer

FPS = 10  # test stream rate


def feed(analyzer, start, seconds, label):
    """Feed `label` for `seconds` starting at `start`; return (events, end_ts)."""
    events = []
    steps = int(seconds * FPS)
    for i in range(steps + 1):
        events += analyzer.observe(start + i / FPS, label)
    return events, start + seconds


def turn_and_return(analyzer, t, label="head_left", hold=1.5, rest=2.0):
    ev1, t = feed(analyzer, t, hold, label)
    ev2, t = feed(analyzer, t + 1 / FPS, rest, "normal")
    return ev1 + ev2, t + 1 / FPS


# ---------- repeated head turning ----------

def test_three_sustained_turns_in_window_flags_once():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    for _ in range(3):
        ev, t = turn_and_return(a, t)
        events += ev
    assert [e.behavior_type for e in events] == ["repeated_head_turning"]


def test_single_turn_is_not_flagged():
    a = TrackBehaviorAnalyzer()
    ev, _ = turn_and_return(a, 0.0)
    assert ev == []


def test_two_turns_are_not_enough():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    for _ in range(2):
        ev, t = turn_and_return(a, t)
        events += ev
    assert events == []


def test_quick_glances_are_ignored():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    for _ in range(10):  # 0.3 s glances, below min_turn_seconds
        ev, t = turn_and_return(a, t, hold=0.3, rest=1.0)
        events += ev
    assert events == []


def test_turns_spread_beyond_window_are_not_flagged():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    for _ in range(3):
        ev, t = turn_and_return(a, t, rest=30.0)  # ~31.5 s apart > 60 s span
        events += ev
    assert events == []


def test_one_long_turn_counts_once_not_repeated():
    a = TrackBehaviorAnalyzer()
    events, _ = feed(a, 0.0, 30.0, "head_right")
    assert events == []


def test_left_then_right_counts_as_two_turns():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    ev, t = feed(a, t, 1.5, "head_left")
    events += ev
    ev, t = feed(a, t + 1 / FPS, 1.5, "head_right")  # no normal in between
    events += ev
    ev, t = feed(a, t + 1 / FPS, 1.5, "head_left")
    events += ev
    assert [e.behavior_type for e in events] == ["repeated_head_turning"]


def test_head_behind_counts_as_a_turn():
    a = TrackBehaviorAnalyzer()
    t, events = 0.0, []
    for _ in range(3):
        ev, t = turn_and_return(a, t, label="head_behind")
        events += ev
    assert len(events) == 1


def test_short_dropout_does_not_break_a_turn():
    a = TrackBehaviorAnalyzer()
    events = []
    events += feed(a, 0.0, 0.6, "head_left")[0]
    events += a.observe(0.8, "normal")   # 1 blip inside tolerance
    events += feed(a, 0.9, 0.6, "head_left")[0]
    # the turn lasted ~1.5 s overall, so it counts as a turn (1 turn: no event)
    assert events == []
    assert len(a._turns) == 1


def test_unreliable_data_is_never_suspicious():
    a = TrackBehaviorAnalyzer()
    events, _ = feed(a, 0.0, 30.0, None)
    assert events == []


def test_events_reset_after_firing():
    a = TrackBehaviorAnalyzer()
    t, fired = 0.0, 0
    for _ in range(6):
        ev, t = turn_and_return(a, t)
        fired += len(ev)
    assert fired == 2  # needs 3 fresh turns for each event


# ---------- sustained lateral leaning ----------

def test_sustained_lean_flags_once():
    a = TrackBehaviorAnalyzer()
    events, _ = feed(a, 0.0, 12.0, "lean")
    assert [e.behavior_type for e in events] == ["sustained_lateral_leaning"]


def test_short_lean_is_ignored():
    a = TrackBehaviorAnalyzer()
    events, _ = feed(a, 0.0, 2.0, "lean")
    assert events == []


def test_lean_can_fire_again_after_returning_to_normal():
    a = TrackBehaviorAnalyzer()
    e1, t = feed(a, 0.0, 6.0, "lean")
    _, t = feed(a, t + 1 / FPS, 3.0, "normal")
    e2, _ = feed(a, t + 1 / FPS, 6.0, "lean")
    assert len(e1) == 1 and len(e2) == 1


def test_thresholds_come_from_config():
    cfg = RuleConfig(min_lean_seconds=1.0)
    a = TrackBehaviorAnalyzer(cfg)
    events, _ = feed(a, 0.0, 1.5, "lean")
    assert len(events) == 1


# ---------- cameras stay separate ----------

def test_same_track_id_on_two_cameras_is_analyzed_separately():
    """0.6 s of head_left on camera 1, then 0.6 s on camera 2 (same track_id).
    Each camera alone is below the 1 s minimum; if they were merged the turn
    would count and 3 repeats would fire an event."""
    mgr = BehaviorAnalyzer()
    events, t = [], 0.0
    for _ in range(3):
        for cam in (1, 2):
            for i in range(7):  # 0.6 s at 10 FPS
                events += mgr.observe(1, cam, 1, t + i / FPS, "head_left")
            t += 0.7
        for i in range(30):  # 3 s of normal on both cameras
            for cam in (1, 2):
                events += mgr.observe(1, cam, 1, t + i / FPS, "normal")
        t += 3.0
    assert events == []


def test_same_track_id_on_two_cameras_each_fire_on_their_own():
    mgr = BehaviorAnalyzer()
    events = []
    for i in range(80):  # 8 s of lean on camera 1 only
        ts = i / FPS
        events += mgr.observe(1, 1, 1, ts, "lean")
        events += mgr.observe(1, 2, 1, ts, "normal")
    assert len(events) == 1


# ---------- head and body labels in the same frame ----------

def test_turning_while_leaning_counts_for_both_rules():
    a = TrackBehaviorAnalyzer(RuleConfig())
    events, t = [], 0.0
    # Lean the whole time; turn the head 3 times meanwhile.
    for i in range(3):
        ev, t = feed(a, t, 1.5, ("head_left", "lean"))
        events += ev
        ev, t = feed(a, t + 1 / FPS, 2.0, ("normal", "lean"))
        events += ev
        t += 1 / FPS
    kinds = sorted(e.behavior_type for e in events)
    assert kinds == ["repeated_head_turning", "sustained_lateral_leaning"]


def test_label_collection_with_none_is_unreliable_data():
    a = TrackBehaviorAnalyzer(RuleConfig())
    events, _ = feed(a, 0.0, 10, (None, None))
    assert events == []
    events, _ = feed(a, 20.0, 10, [])
    assert events == []
