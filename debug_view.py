"""Draws points, IDs and FPS."""

from collections import deque

import cv2
import numpy as np

# The 21-point hand skeleton: pairs of landmark numbers joined by a line.
HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),          # thumb
    (0, 5), (5, 6), (6, 7), (7, 8),          # index finger
    (5, 9), (9, 10), (10, 11), (11, 12),     # middle finger
    (9, 13), (13, 14), (14, 15), (15, 16),   # ring finger
    (13, 17), (17, 18), (18, 19), (19, 20),  # little finger
    (0, 17),                                 # edge of the palm
)

# BGR colours. A different colour for each of up to 8 hands (4 children).
HAND_COLORS = ((0, 255, 0), (255, 160, 0), (0, 160, 255), (255, 0, 255),
               (255, 255, 0), (0, 255, 255), (160, 80, 255), (80, 200, 120))
ROI_COLOR = (0, 200, 255)       # BGR orange: the table area given to the detector
BANNER_COLOR = (0, 0, 200)      # BGR red
FINGERTIP_COLOR = (0, 0, 255)


class FpsMeter:
    """Frames per second over the last second."""

    def __init__(self, window_s=1.0):
        self.window_s = window_s
        self.times = deque()

    def tick(self, now):
        self.times.append(now)
        while now - self.times[0] > self.window_s:
            self.times.popleft()
        if len(self.times) < 2:
            return 0.0
        return (len(self.times) - 1) / (self.times[-1] - self.times[0])


def put_text(image, text, origin, color=(0, 255, 0), scale=0.7):
    """Text with a dark outline so it can be read on any background."""
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 2, cv2.LINE_AA)


def draw_hands(image, hands, ids=None):
    """Draws every hand's skeleton, its index fingertip and a label. Changes image.

    ids: one ID per hand, once tracker.py exists. Until then hands are
    numbered 1, 2, ... in the order the detector returned them.
    """
    height, width = image.shape[:2]
    for n, hand in enumerate(hands):
        hand_id = ids[n] if ids is not None else n + 1
        color = HAND_COLORS[(hand_id - 1) % len(HAND_COLORS)]
        points = [(int(x * width), int(y * height)) for x, y, _ in hand.landmarks]
        for a, b in HAND_CONNECTIONS:
            cv2.line(image, points[a], points[b], color, 2, cv2.LINE_AA)
        for p in points:
            cv2.circle(image, p, 3, color, -1, cv2.LINE_AA)
        tip = points[8]
        cv2.circle(image, tip, 9, FINGERTIP_COLOR, 2, cv2.LINE_AA)
        x, y = hand.index_tip
        put_text(image, f"#{hand_id} {hand.handedness} ({x:.2f}, {y:.2f})",
                 (points[0][0] - 40, min(points[0][1] + 28, height - 8)), color, 0.55)
    return image


SMOOTHED_COLOR = (0, 220, 0)    # BGR green: the smoothed fingertip the game gets


def draw_roi(image, roi):
    """The table area as a rectangle; nothing for the full frame. Changes image."""
    if roi is None or roi.is_full:
        return image
    height, width = image.shape[:2]
    left, top, w, h = roi.pixel_rect(width, height)
    cv2.rectangle(image, (left, top), (left + w - 1, top + h - 1), ROI_COLOR, 2, cv2.LINE_AA)
    put_text(image, "table area (roi)", (left + 6, top + h - 10), ROI_COLOR, 0.55)
    return image


def draw_disconnected(image):
    """A red "DISCONNECTED" banner across the middle. Changes image."""
    height, width = image.shape[:2]
    top, bottom = height // 2 - 40, height // 2 + 40
    cv2.rectangle(image, (0, top), (width - 1, bottom), BANNER_COLOR, -1)
    text = "DISCONNECTED - reconnecting"
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.2, 3)
    put_text(image, text, ((width - tw) // 2, height // 2 + th // 2), (255, 255, 255), 1.2)
    return image


def blank_image(size, fallback=(1280, 720)):
    """A dark image of size (width, height), for when no camera image exists."""
    width, height = size or fallback
    return np.full((height, width, 3), 40, dtype=np.uint8)


def draw_pipeline(image, result, fps, clients=None, last_event=None, roi=None):
    """The main.py preview for one pipeline.StepResult. Changes image.

    Hands with their skeleton and raw fingertip (red ring), the smoothed and
    mapped point the game gets (green dot), the table area (roi, if not the
    full frame), a DISCONNECTED banner while a network camera is down, and a
    status line: FPS, hands, connected games (None: not publishing) and the
    last event, if given.
    """
    draw_roi(image, roi)
    if not getattr(result, "connected", True):
        draw_disconnected(image)
    draw_hands(image, [t.hand for t in result.tracked], ids=[t.id for t in result.tracked])
    height, width = image.shape[:2]
    for hand in result.hands:
        p = (int(hand.x * (width - 1)), int(hand.y * (height - 1)))
        cv2.circle(image, p, 6, SMOOTHED_COLOR, -1, cv2.LINE_AA)
    line = f"{fps:5.1f} FPS   hands: {len(result.hands)}"
    line += "   games: off" if clients is None else f"   games: {clients}"
    put_text(image, line, (10, 30), (0, 255, 0), 0.8)
    if last_event is not None:
        put_text(image, f"{last_event.name} #{last_event.hand_id}", (10, 62), (0, 255, 255), 0.8)
    return image
