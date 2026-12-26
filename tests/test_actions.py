"""Hold-to-select tests with generated finger paths. No camera, no sleeping."""

import math
import random

import numpy as np
import pytest

import messages
from actions import HOLD_CANCEL, HOLD_START, SELECT, ActionDetector, Event
from config import load_config
from detector import Hand
from tracker import HandTracker

STEP = 33   # ms between frames, about 30 FPS


def detector(**kwargs):
    """Defaults as in config.yaml: 1 s hold, radius 0.03, hold_start 200 ms, grace 300 ms."""
    return ActionDetector(**kwargs)


def frames(path, start=0, step=STEP, hand_id=1):
    """path: list of (x, y) or None (hand not visible). Returns [(ts, hands)]."""
    out = []
    for i, p in enumerate(path):
        out.append((start + i * step, [] if p is None else [(hand_id, *p)]))
    return out


def still(x, y, ms, start=0):
    """A finger at (x, y) for ms milliseconds, from start."""
    return frames([(x, y)] * (ms // STEP + 1), start)


def run(det, frame_list):
    events = []
    for ts, hands in frame_list:
        events += det.update(ts, hands)
    return events


def names(events):
    return [e.name for e in events]


# --- the basic hold --------------------------------------------------------

def test_still_finger_gives_hold_start_then_one_select_at_hold_seconds():
    events = run(detector(), still(0.5, 0.5, 3000))
    assert names(events) == [HOLD_START, SELECT]
    start, select = events
    assert start == Event(HOLD_START, 1, 0.5, 0.5, 231)        # first frame >= 200 ms
    assert select.timestamp_ms == 1023                         # first frame >= 1000 ms
    assert (select.x, select.y) == pytest.approx((0.5, 0.5))


def test_moving_finger_never_selects():
    path = [(0.1 + 0.01 * i, 0.5) for i in range(80)]          # 0.3 per second
    assert run(detector(), frames(path)) == []


def test_slowly_drifting_finger_starts_and_cancels_but_never_selects():
    path = [(0.1 + 0.002 * i, 0.5) for i in range(200)]        # leaves 0.03 every 15 frames
    events = run(detector(), frames(path))
    assert SELECT not in names(events)
    assert names(events)[:2] == [HOLD_START, HOLD_CANCEL]
    # every hold_start is cancelled, except perhaps the hold still running at the end
    assert names(events).count(HOLD_START) - names(events).count(HOLD_CANCEL) in (0, 1)


def test_jitter_inside_the_radius_still_selects():
    rng = random.Random(1)
    path = [(0.5 + rng.uniform(-0.02, 0.02), 0.5 + rng.uniform(-0.02, 0.02))
            for _ in range(40)]                                # max distance 0.028
    path[0] = (0.5, 0.5)                                       # anchor in the middle
    events = run(detector(), frames(path))
    assert names(events) == [HOLD_START, SELECT]
    assert (events[0].x, events[0].y) == (0.5, 0.5)            # hold_start at the anchor


def test_jitter_outside_the_radius_resets():
    path = [(0.5, 0.5) if i % 2 == 0 else (0.54, 0.5) for i in range(60)]
    assert run(detector(), frames(path)) == []


@pytest.mark.parametrize("dx, dy", [(0.03, 0), (0, -0.03),
                                    (0.03 * math.cos(1), 0.03 * math.sin(1))])
def test_exactly_on_the_radius_counts_as_inside(dx, dy):
    path = [(0.5, 0.5) if i % 2 == 0 else (0.5 + dx, 0.5 + dy) for i in range(40)]
    assert SELECT in names(run(detector(), frames(path)))


def test_just_outside_the_radius_resets():
    path = [(0.5, 0.5) if i % 2 == 0 else (0.5301, 0.5) for i in range(60)]
    assert run(detector(), frames(path)) == []


# --- after a select --------------------------------------------------------

def test_one_select_until_the_finger_leaves_then_a_second_hold_works():
    det = detector()
    first = run(det, still(0.3, 0.3, 3000))                    # held for 3 s
    assert names(first) == [HOLD_START, SELECT]
    # Leave the circle: no hold_cancel after a select. A new hold starts where it left.
    second = run(det, still(0.6, 0.6, 1500, start=3033))
    assert names(second) == [HOLD_START, SELECT]
    assert second[0] == Event(HOLD_START, 1, 0.6, 0.6, 3033 + 231)
    assert second[1].timestamp_ms == 3033 + 1023


def test_no_new_hold_while_finger_stays_after_select():
    det = detector()
    run(det, still(0.3, 0.3, 1100))
    assert run(det, still(0.31, 0.3, 5000, start=1122)) == []  # still inside the circle


# --- two hands -------------------------------------------------------------

def test_two_hands_are_independent_and_can_select_at_the_same_time():
    det = detector()
    events = []
    for i in range(50):
        t = i * STEP
        hands = [(1, 0.2, 0.2), (2, 0.8, 0.8)]                 # both still
        hands.append((3, 0.1 + 0.02 * i, 0.5))                 # a third one moving
        events += det.update(t, hands)
    by_hand = {h: names([e for e in events if e.hand_id == h]) for h in (1, 2, 3)}
    assert by_hand == {1: [HOLD_START, SELECT], 2: [HOLD_START, SELECT], 3: []}
    selects = [e for e in events if e.name == SELECT]
    assert selects[0].timestamp_ms == selects[1].timestamp_ms == 1023


def test_second_hand_starting_later_selects_later():
    det = detector()
    events = []
    for i in range(60):
        t = i * STEP
        hands = [(1, 0.2, 0.2)] + ([(2, 0.8, 0.8)] if t >= 495 else [])
        events += det.update(t, hands)
    selects = {e.hand_id: e.timestamp_ms for e in events if e.name == SELECT}
    assert selects == {1: 1023, 2: 1518}


# --- hand missing ----------------------------------------------------------

def test_hand_missing_shorter_than_grace_continues_the_hold():
    path = [(0.5, 0.5)] * 13 + [None] * 8 + [(0.5, 0.5)] * 20  # gone 396 -> 693: 297 ms
    events = run(detector(), frames(path))
    assert names(events) == [HOLD_START, SELECT]
    assert events[1].timestamp_ms == 1023                      # still counted from the anchor


def test_hand_missing_longer_than_grace_resets_with_hold_cancel():
    det = detector()
    path = [(0.5, 0.5)] * 13 + [None] * 12 + [(0.5, 0.5)] * 40  # last seen 396 ms
    events = run(det, frames(path))
    assert names(events) == [HOLD_START, HOLD_CANCEL, HOLD_START, SELECT]
    cancel = events[1]
    assert cancel == Event(HOLD_CANCEL, 1, 0.5, 0.5, 726)       # first frame > 396 + 300
    back_at = 25 * STEP
    assert events[2].timestamp_ms == back_at + 231               # a brand-new hold
    assert events[3].timestamp_ms == back_at + 1023


def test_no_hold_cancel_without_hold_start():
    path = [(0.5, 0.5)] * 5 + [None] * 20                      # lost after 132 ms
    assert run(detector(), frames(path)) == []
    path = [(0.5, 0.5)] * 5 + [(0.7, 0.5)]                     # leaves after 132 ms
    assert run(detector(), frames(path)) == []


def test_no_hold_cancel_after_select():
    path = [(0.5, 0.5)] * 40 + [None] * 20                     # selected, then lost
    assert names(run(detector(), frames(path))) == [HOLD_START, SELECT]
    path = [(0.5, 0.5)] * 40 + [(0.9, 0.9)]                    # selected, then leaves
    assert names(run(detector(), frames(path))) == [HOLD_START, SELECT]


def test_gap_between_timestamps_longer_than_grace_counts_as_lost():
    det = detector()
    events = run(det, still(0.5, 0.5, 500))                    # hold_start at 231
    events += det.update(900, [(1, 0.5, 0.5)])                 # next frame 405 ms later
    assert names(events) == [HOLD_START, HOLD_CANCEL]
    assert events[1].timestamp_ms == 900
    later = run(det, still(0.5, 0.5, 1500, start=933))
    assert names(later) == [HOLD_START, SELECT]
    assert later[1].timestamp_ms - 900 >= 1000                 # counted from the new anchor


def test_gap_within_grace_continues():
    det = detector()
    events = run(det, still(0.5, 0.5, 500))                    # last frame 495
    events += run(det, still(0.5, 0.5, 1000, start=790))       # 295 ms later
    assert names(events) == [HOLD_START, SELECT]


# --- position, time and memory --------------------------------------------

def test_select_position_is_the_average_during_the_hold():
    rng = random.Random(7)
    path = [(0.4, 0.6)] + [(0.4 + rng.uniform(0, 0.02), 0.6 - rng.uniform(0, 0.02))
                           for _ in range(39)]
    events = run(detector(), frames(path))
    select = events[1]
    held = path[: select.timestamp_ms // STEP + 1]             # anchor .. select frame
    assert select.x == pytest.approx(sum(p[0] for p in held) / len(held))
    assert select.y == pytest.approx(sum(p[1] for p in held) / len(held))
    assert (select.x, select.y) != (0.4, 0.6)                  # not the anchor
    assert (events[0].x, events[0].y) == (0.4, 0.6)            # hold_start: the anchor


def test_hold_cancel_uses_the_anchor_point():
    path = [(0.4, 0.6)] * 3 + [(0.41, 0.61)] * 8 + [(0.6, 0.6)]
    events = run(detector(), frames(path))
    assert events[-1] == Event(HOLD_CANCEL, 1, 0.4, 0.6, 11 * STEP)


def test_old_and_repeated_timestamps_are_ignored():
    det = detector()
    assert run(det, still(0.5, 0.5, 300)) != []                # hold_start at 231
    # A late frame from the past with the finger far away must not break the hold.
    assert det.update(100, [(1, 0.9, 0.9)]) == []
    assert det.update(297, [(1, 0.9, 0.9)]) == []              # same as the last one
    events = run(det, still(0.5, 0.5, 900, start=330))
    assert names(events) == [SELECT] and events[0].timestamp_ms == 1023


def test_lost_hands_are_removed_from_memory():
    det = detector()
    for i in range(100):                                       # 100 hands come and go
        det.update(i * 400, [(i + 1, 0.5, 0.5)])
    assert det.hand_ids == {100}                               # the others were forgotten
    last = 99 * 400
    det.update(last + 200, [])
    assert det.hand_ids == {100}                               # within the grace period
    det.update(last + 301, [])
    assert det.hand_ids == set()


def test_actions_disabled_gives_no_events():
    det = detector(enabled=False)
    assert run(det, still(0.5, 0.5, 3000)) == []
    assert det.hand_ids == set()


def test_reset_forgets_hands_and_time():
    det = detector()
    run(det, still(0.5, 0.5, 600))                             # hold_start sent
    det.reset()
    assert det.hand_ids == set()
    # Time may start again from 0 (e.g. a new video), and no hold_cancel for the old hold.
    events = run(det, still(0.2, 0.2, 1500))
    assert names(events) == [HOLD_START, SELECT]
    assert events[1].timestamp_ms == 1023


def test_same_id_twice_in_one_frame_uses_the_first():
    det = detector()
    events = []
    for i in range(40):
        events += det.update(i * STEP, [(1, 0.5, 0.5), (1, 0.9, 0.1)])
    assert names(events) == [HOLD_START, SELECT]


# --- input forms, settings -----------------------------------------------------

def test_hands_as_messages_hand_dicts():
    det = detector()
    events = []
    for i in range(40):
        events += det.update(i * STEP, [messages.hand(4, 0.25, 0.75, 0.9)])
    assert names(events) == [HOLD_START, SELECT] and events[1].hand_id == 4


def test_events_can_be_turned_into_messages():
    events = run(detector(), still(0.42, 0.63, 1100))
    for e in events:
        msg = messages.event(e.timestamp_ms, e.hand_id, e.x, e.y, name=e.name)
        assert msg["name"] == e.name


def test_custom_settings():
    det = detector(hold_seconds=0.5, hold_radius=0.1, hold_start_ms=0, hold_grace_ms=50)
    events = run(det, still(0.5, 0.5, 1000))
    assert [(e.name, e.timestamp_ms) for e in events] == [(HOLD_START, 0), (SELECT, 528)]
    # grace 50 ms: one missing frame (66 ms between two frames) already loses the hand
    events = run(detector(hold_grace_ms=50),
                 frames([(0.5, 0.5)] * 10 + [None] + [(0.5, 0.5)] * 40))
    assert names(events) == [HOLD_START, HOLD_CANCEL, HOLD_START, SELECT]


def test_grace_shorter_than_the_frame_interval_makes_every_frame_a_loss():
    # Documented trap: the gap between two normal frames (33 ms here) is longer
    # than a 0 ms grace, so the hand counts as lost on every frame and no hold
    # can ever complete. hold_grace_ms must be longer than the frame interval.
    events = run(detector(hold_grace_ms=0, hold_start_ms=0), still(0.5, 0.5, 3000))
    assert SELECT not in names(events)


def test_hold_start_must_come_before_select():
    with pytest.raises(ValueError):
        ActionDetector(hold_seconds=0.2, hold_start_ms=200)


def test_from_config(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "source: 0\nmax_hands: 4\nwidth: 1280\nheight: 720\nfps: 30\n"
        "hold_seconds: 0.5\nhold_radius: 0.05\nport: 8765\nmodel_path: m.task\n"
        "hold_start_ms: 100\nhold_grace_ms: 50\nactions_enabled: false\n", encoding="utf-8")
    det = ActionDetector.from_config(load_config(tmp_path / "config.yaml"))
    assert (det.hold_ms, det.hold_radius, det.hold_start_ms, det.hold_grace_ms, det.enabled) \
        == (500, 0.05, 100, 50, False)


# --- with the real tracker -------------------------------------------------------

def hand_at(x, y):
    """A detector.Hand with all 21 points at (x, y), as in test_tracker.py."""
    return Hand(np.tile([x, y, 0.0], (21, 1)).astype(np.float32), "Right", 0.9)


def run_with_tracker(path):
    """path: (x, y) or None per frame, through HandTracker into ActionDetector."""
    tracker, det, events, ids = HandTracker(), detector(), [], []
    for i, p in enumerate(path):
        t = i * STEP
        tracked = tracker.update([] if p is None else [hand_at(*p)], t)
        ids += [th.id for th in tracked]
        events += det.update(t, [(th.id, *th.hand.index_tip) for th in tracked])
    return events, ids


def test_tracker_keeps_the_id_through_a_short_dropout_and_the_hold_continues():
    # The tracker leaves a missing hand out of its output and gives it the same
    # id when it comes back within 300 ms.
    events, ids = run_with_tracker([(0.5, 0.5)] * 13 + [None] * 8 + [(0.5, 0.5)] * 20)
    assert set(ids) == {1}
    assert names(events) == [HOLD_START, SELECT]


def test_hand_back_after_a_long_dropout_is_a_new_hand_with_a_new_hold():
    # After more than 300 ms the tracker forgets the hand; it comes back as hand 2
    # (ids are never reused). Hand 1's hold is cancelled, hand 2 starts from scratch.
    events, ids = run_with_tracker([(0.5, 0.5)] * 13 + [None] * 12 + [(0.5, 0.5)] * 40)
    assert ids[0] == 1 and ids[-1] == 2 and set(ids) == {1, 2}
    assert [(e.name, e.hand_id) for e in events] == [
        (HOLD_START, 1), (HOLD_CANCEL, 1), (HOLD_START, 2), (SELECT, 2)]
