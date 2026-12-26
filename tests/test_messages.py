import json
import math
from pathlib import Path

import pytest

import messages

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"


def load(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def roundtrip(msg):
    """What the game receives: the message after JSON encoding and decoding."""
    return json.loads(json.dumps(msg))


def test_frame_matches_sample():
    msg = messages.frame(
        152340,
        [
            messages.hand(1, 0.42, 0.63, 0.94),
            messages.hand(3, 0.77, 0.18, 0.88),
        ],
    )
    assert roundtrip(msg) == load("frame.sample.json")


def test_empty_frame_matches_sample():
    msg = messages.frame(152373, [])
    assert roundtrip(msg) == load("frame_empty.sample.json")
    assert msg["hands"] == []


def test_event_matches_sample():
    msg = messages.event(153400, hand_id=1, x=0.42, y=0.63)
    assert roundtrip(msg) == load("event.sample.json")


def test_hold_start_event_matches_sample():
    msg = messages.event(152600, hand_id=1, x=0.42, y=0.63, name="hold_start")
    assert roundtrip(msg) == load("event_hold_start.sample.json")


def test_hold_cancel_event_matches_sample():
    msg = messages.event(154950, hand_id=3, x=0.77, y=0.18, name="hold_cancel")
    assert roundtrip(msg) == load("event_hold_cancel.sample.json")


def test_grab_event_matches_sample():
    msg = messages.event(155200, hand_id=2, x=0.30, y=0.55, name="grab")
    assert roundtrip(msg) == load("event_grab.sample.json")


def test_release_event_matches_sample():
    msg = messages.event(156800, hand_id=2, x=0.62, y=0.48, name="release")
    assert roundtrip(msg) == load("event_release.sample.json")


def test_event_names():
    assert messages.EVENT_NAMES == ("select", "hold_start", "hold_cancel", "grab", "release")


@pytest.mark.parametrize("x, y", [(0, 0), (1, 1), (0.0, 1.0)])
def test_edges_are_accepted(x, y):
    assert messages.hand(1, x, y, 0.9)["x"] == x
    assert messages.event(0, 1, x, y)["y"] == y


BAD_COORDS = [-0.01, 1.01, -1, 2, math.nan, math.inf, "0.5", None, True]


@pytest.mark.parametrize("bad", BAD_COORDS)
def test_hand_rejects_invalid_x_and_y(bad):
    with pytest.raises(ValueError):
        messages.hand(1, bad, 0.5, 0.9)
    with pytest.raises(ValueError):
        messages.hand(1, 0.5, bad, 0.9)


@pytest.mark.parametrize("bad", BAD_COORDS)
def test_event_rejects_invalid_x_and_y(bad):
    with pytest.raises(ValueError):
        messages.event(0, 1, bad, 0.5)
    with pytest.raises(ValueError):
        messages.event(0, 1, 0.5, bad)


def test_event_rejects_unknown_name():
    with pytest.raises(ValueError):
        messages.event(0, 1, 0.5, 0.5, name="drag")
