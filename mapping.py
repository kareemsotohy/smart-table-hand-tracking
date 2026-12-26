"""Converts image points to 0-1 game coordinates.

    clean = map_hands(smoother.update(timestamp_ms, tracked_hands))
    frame = messages.frame(timestamp_ms, [messages.hand(*h) for h in clean])

Order in the pipeline: tracker -> smoothing -> mapping.
"""

import math
from typing import NamedTuple


class GameHand(NamedTuple):
    """One hand as the game sees it (docs/message-format.md)."""
    id: int
    x: float            # 0 = left edge, 1 = right edge
    y: float            # 0 = top edge, 1 = bottom edge
    confidence: float   # 0-1


def _clamp01(v):
    return min(1.0, max(0.0, v))


def map_point(x, y):
    """Image point (0-1, as MediaPipe gives it) -> game point (0-1).

    The whole camera image is the 0-1 range, so this only clamps to 0-1
    (MediaPipe can give points slightly outside the image). The output is not
    mirrored: x grows to the right of the camera image.

    Camera-to-screen calibration is not done here: the browser adapter does it
    (adapter/hand-adapter.js, a perspective transform from four points), and a
    game that reads the WebSocket directly can do the same. Games therefore
    always get camera coordinates.
    """
    return _clamp01(x), _clamp01(y)


def map_hands(tracked_hands):
    """TrackedHand list (after smoothing) -> GameHand list, same order.

    The point is the index fingertip; confidence is the detector's handedness
    score. A hand whose fingertip is not a finite number is left out.
    """
    out = []
    for tracked in tracked_hands:
        x, y = tracked.hand.index_tip
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        gx, gy = map_point(x, y)
        confidence = _clamp01(float(tracked.hand.handedness_score))
        out.append(GameHand(tracked.id, gx, gy, confidence))
    return out
