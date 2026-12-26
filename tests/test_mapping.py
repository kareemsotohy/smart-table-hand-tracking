"""Coordinate mapping tests. No camera."""

import math

import numpy as np
import pytest

import messages
from detector import INDEX_TIP, Hand
from mapping import GameHand, map_hands, map_point
from smoothing import HandSmoother
from tracker import HandTracker, TrackedHand


def tracked(hand_id, x, y, score=0.9):
    landmarks = np.full((21, 3), 0.5, dtype=np.float32)
    landmarks[INDEX_TIP] = [x, y, 0.0]
    return TrackedHand(hand_id, Hand(landmarks, "Right", score))


@pytest.mark.parametrize("point", [(0.0, 0.0), (1.0, 1.0), (0.25, 0.75), (0.5, 0.0)])
def test_points_inside_are_unchanged_and_not_mirrored(point):
    assert map_point(*point) == point


@pytest.mark.parametrize("point, expected", [
    ((-0.0001, 0.5), (0.0, 0.5)),       # just outside
    ((1.0001, 0.5), (1.0, 0.5)),
    ((0.5, -0.0001), (0.5, 0.0)),
    ((0.5, 1.0001), (0.5, 1.0)),
    ((-3.0, 7.0), (0.0, 1.0)),          # far outside
    ((math.inf, -math.inf), (1.0, 0.0)),
])
def test_points_outside_are_clamped(point, expected):
    assert map_point(*point) == expected


def test_map_hands_gives_id_fingertip_and_confidence():
    out = map_hands([tracked(2, 0.3, 0.4, score=0.85), tracked(5, 0.7, 0.1, score=0.6)])
    assert out == [GameHand(2, pytest.approx(0.3), pytest.approx(0.4), pytest.approx(0.85)),
                   GameHand(5, pytest.approx(0.7), pytest.approx(0.1), pytest.approx(0.6))]
    assert all(type(v) is float for h in out for v in h[1:])
    assert type(out[0].id) is int


def test_map_hands_clamps_values_just_outside():
    [h] = map_hands([tracked(1, -0.002, 1.003)])
    assert (h.x, h.y) == (0.0, 1.0)


def test_map_hands_drops_non_finite_points():
    out = map_hands([tracked(1, math.nan, 0.5), tracked(2, 0.5, 0.5)])
    assert [h.id for h in out] == [2]


def test_map_hands_empty():
    assert map_hands([]) == []


@pytest.mark.parametrize("x, y", [(-0.01, 0.5), (1.01, 1.2), (0.0, 1.0), (0.4, 0.6)])
def test_output_is_accepted_by_messages(x, y):
    [h] = map_hands([tracked(3, x, y)])
    msg = messages.frame(1000, [messages.hand(*h)])
    assert msg["hands"] == [{"id": 3, "x": h.x, "y": h.y, "confidence": h.confidence}]


def test_raw_points_outside_are_rejected_by_messages_without_mapping():
    # Why mapping clamps: the message format refuses points outside 0-1.
    with pytest.raises(ValueError):
        messages.hand(1, 1.01, 0.5, 0.9)


def test_pipeline_tracker_smoothing_mapping_gives_valid_frames():
    # A hand moving off the right edge: tracker -> smoothing -> mapping -> message.
    tracker, smoother = HandTracker(), HandSmoother()
    for i in range(40):
        x = 0.8 + 0.01 * i                       # goes up to 1.19, outside the image
        hand = tracked(0, x, 0.5).hand
        ts = i * 33
        clean = map_hands(smoother.update(ts, tracker.update([hand], ts, 1.0)))
        msg = messages.frame(ts, [messages.hand(*h) for h in clean])
        assert [h["id"] for h in msg["hands"]] == [1]
        assert 0.0 <= msg["hands"][0]["x"] <= 1.0
    assert msg["hands"][0]["x"] == 1.0
