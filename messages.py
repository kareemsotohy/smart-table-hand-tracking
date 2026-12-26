"""Builds the JSON messages the tracking service sends to the game.

Format and field meanings: docs/message-format.md.
Each function returns a dict; the publisher sends it as one JSON object per
WebSocket message (json.dumps). Standard library only.
"""

import math

VERSION = 1
# grab and release are reserved: the tracker does not produce them in v1.0.0
# (no pinch detection), but games and the adapter already handle them.
EVENT_NAMES = ("select", "hold_start", "hold_cancel", "grab", "release")


def _check_coord(name, value):
    """Return value as float if it is a number from 0 to 1, else raise ValueError."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number from 0 to 1, got {value!r}")
    if math.isnan(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be from 0 to 1, got {value!r}")
    return float(value)


def hand(id, x, y, confidence):
    """One visible hand.

    id: tracker ID, never reused within one run.
    x, y: index fingertip, 0 to 1, origin at the top left of the camera
          image, not mirrored.
    confidence: MediaPipe handedness score, a rough quality signal only.
    """
    return {
        "id": id,
        "x": _check_coord("x", x),
        "y": _check_coord("y", y),
        "confidence": confidence,
    }


def frame(timestamp_ms, hands):
    """Message sent for every processed image.

    timestamp_ms: milliseconds since the service started.
    hands: list of hand() dicts; [] when no hand is visible.
    """
    return {
        "type": "frame",
        "version": VERSION,
        "timestamp_ms": timestamp_ms,
        "hands": list(hands),
    }


def event(timestamp_ms, hand_id, x, y, name="select"):
    """Message sent once, when an action happens.

    name: "select", "hold_start", "hold_cancel", "grab" or "release"
          (see docs/message-format.md).
    hand_id: the id of the hand that did it.
    x, y: index fingertip at that moment, same rules as in hand().
    """
    if name not in EVENT_NAMES:
        raise ValueError(f"unknown event name {name!r}, expected one of {EVENT_NAMES}")
    return {
        "type": "event",
        "version": VERSION,
        "timestamp_ms": timestamp_ms,
        "name": name,
        "hand_id": hand_id,
        "x": _check_coord("x", x),
        "y": _check_coord("y", y),
    }
