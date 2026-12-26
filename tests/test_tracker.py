import numpy as np
import pytest

from detector import Hand
from tracker import HandTracker, best_assignment, palm_center

STEP_MS = 33   # about 30 FPS


def hand_at(x, y):
    """A hand whose palm centre is (x, y)."""
    return Hand(np.tile([x, y, 0.0], (21, 1)).astype(np.float32), "Right", 0.9)


def run(tracker, frames, start_ms=0, aspect=1.0):
    """frames: list of lists of (x, y). Returns the IDs of each frame."""
    out = []
    for i, positions in enumerate(frames):
        tracked = tracker.update([hand_at(*p) for p in positions], start_ms + i * STEP_MS, aspect)
        out.append([t.id for t in tracked])
    return out


def test_first_hands_get_ids_1_2_3():
    ids = run(HandTracker(), [[(0.1, 0.5), (0.5, 0.5), (0.9, 0.5)]])
    assert ids == [[1, 2, 3]]


def test_id_stays_while_hand_moves():
    frames = [[(0.2 + 0.01 * i, 0.5)] for i in range(30)]
    assert {tuple(f) for f in run(HandTracker(), frames)} == {(1,)}


def test_id_follows_hand_when_order_from_mediapipe_changes():
    a, b = (0.2, 0.5), (0.8, 0.5)
    ids = run(HandTracker(), [[a, b], [b, a], [a, b], [b, a]])
    assert ids == [[1, 2], [2, 1], [1, 2], [2, 1]]


def test_hands_approaching_each_other_keep_ids():
    frames = [[(0.2 + 0.02 * i, 0.5), (0.8 - 0.02 * i, 0.5)] for i in range(10)]
    ids = run(HandTracker(), frames)
    assert all(f == [1, 2] for f in ids)


def test_crossing_hands_keep_ids():
    # Two hands pass through each other, 0.01 apart vertically, 0.05 per frame each.
    # Matching to the nearest last position alone would swap them at the crossing;
    # predicting from speed does not.
    frames = []
    for i in range(16):
        x = 0.12 + 0.05 * i
        frames.append([(x, 0.495), (1.0 - x, 0.505)])
    ids = run(HandTracker(), frames)
    assert all(f == [1, 2] for f in ids)


def test_short_dropout_keeps_id():
    t = HandTracker(max_missing_ms=300)
    first = run(t, [[(0.5, 0.5)]] * 3)
    gap = run(t, [[], [], []], start_ms=3 * STEP_MS)            # about 100 ms lost
    back = run(t, [[(0.5, 0.5)]], start_ms=6 * STEP_MS)
    assert first[-1] == [1] and gap == [[], [], []] and back == [[1]]


def test_hand_lost_too_long_gets_a_new_id():
    t = HandTracker(max_missing_ms=300)
    run(t, [[(0.5, 0.5)]])
    back = t.update([hand_at(0.5, 0.5)], 1000)
    assert [x.id for x in back] == [2]   # the old track expired; 1 is never given again


def test_lost_id_is_not_given_to_a_new_hand_during_grace_period():
    t = HandTracker(max_missing_ms=300)
    run(t, [[(0.2, 0.5), (0.8, 0.5)]])
    # hand 2 disappears, a different hand appears far from where hand 2 was
    tracked = t.update([hand_at(0.2, 0.5), hand_at(0.5, 0.1)], STEP_MS)
    assert [x.id for x in tracked] == [1, 3]


def test_hand_that_jumps_too_far_is_a_new_hand():
    t = HandTracker(max_distance=0.2)
    run(t, [[(0.1, 0.5)]])
    tracked = t.update([hand_at(0.9, 0.5)], STEP_MS)
    assert [x.id for x in tracked] == [2]


def test_ids_are_never_reused():
    t = HandTracker(max_missing_ms=300)
    t.update([hand_at(0.2, 0.5), hand_at(0.8, 0.5)], 0)
    t.update([hand_at(0.8, 0.5)], 33)          # hand 1 gone
    t.update([hand_at(0.8, 0.5)], 200)
    t.update([hand_at(0.8, 0.5)], 400)         # hand 1 forgotten, hand 2 still here
    tracked = t.update([hand_at(0.8, 0.5), hand_at(0.4, 0.5)], 433)
    assert [x.id for x in tracked] == [2, 3]   # the new hand does not get 1


def test_hand_lost_too_long_comes_back_with_a_new_id():
    t = HandTracker(max_missing_ms=300)
    t.update([hand_at(0.5, 0.5)], 0)
    t.update([], 200)
    assert [x.id for x in t.update([hand_at(0.5, 0.5)], 300)] == [1]    # within 300 ms
    t.update([], 400)
    assert [x.id for x in t.update([hand_at(0.5, 0.5)], 601)] == [2]    # gone 301 ms


def test_many_hands_coming_and_going_never_share_an_id():
    t = HandTracker(max_missing_ms=100)
    seen = []
    for i in range(20):                         # a new hand every 500 ms
        seen += [x.id for x in t.update([hand_at(0.1 + 0.04 * i, 0.5)], i * 500)]
    assert seen == list(range(1, 21))


def test_up_to_four_hands():
    pts = [(0.1, 0.2), (0.4, 0.8), (0.6, 0.3), (0.9, 0.7)]
    ids = run(HandTracker(), [pts, pts[::-1], pts])
    assert ids == [[1, 2, 3, 4], [4, 3, 2, 1], [1, 2, 3, 4]]


def test_empty_frames_and_reset():
    t = HandTracker()
    assert t.update([], 0) == []
    run(t, [[(0.5, 0.5)]])
    t.reset()
    assert [x.id for x in t.update([hand_at(0.1, 0.1)], 1000)] == [1]


def test_distance_is_measured_with_aspect_ratio():
    a, b = hand_at(0.5, 0.5), hand_at(0.6, 0.5)
    wide = np.linalg.norm(palm_center(a, 16 / 9) - palm_center(b, 16 / 9))
    assert wide == pytest.approx(0.1 * 16 / 9)


def test_output_keeps_hand_objects_and_order():
    hands = [hand_at(0.2, 0.5), hand_at(0.8, 0.5)]
    tracked = HandTracker().update(hands, 0)
    assert [t.hand for t in tracked] == hands


def test_best_assignment_beats_picking_the_nearest_one_by_one():
    # Taking detection 0's nearest track (track 0, cost 1.0) leaves detection 1 with
    # nothing; the best pairing is detection 0 -> track 1 and detection 1 -> track 0.
    costs = [[1.0, 1.2],
             [1.1, None]]
    assert best_assignment(costs, unmatched_cost=5.0) == {0: 1, 1: 0}


def test_best_assignment_leaves_a_detection_unmatched_when_no_track_is_close():
    assert best_assignment([[None]], unmatched_cost=5.0) == {}
