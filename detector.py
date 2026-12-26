"""MediaPipe Hand Landmarker wrapper.

    with HandDetector(config.model_path, config.max_hands) as detector:
        for hand in detector.detect(frame.image, frame.timestamp_ms):
            hand.index_tip   # (x, y), 0-1, (0, 0) is the top left of the image

Uses MediaPipe's VIDEO mode: it tracks hands from one frame to the next, which
is faster and steadier than detecting from scratch every time. It needs
timestamps that always increase, which Frame.timestamp_ms does.

MediaPipe sometimes reports one hand twice (two skeletons on the same hand,
seen on a real webcam in low light). Hands whose boxes overlap almost
completely are treated as one: the more confident one is kept.

Table area (roi): when the camera sees more than the table, only the table
rectangle is given to MediaPipe, whose palm detector works on a downscaled
image, so hands are bigger there. The landmarks are converted back to
full-frame coordinates (crop_to_frame), so everything after the detector still
works in full-frame camera coordinates. Hands whose index fingertip lies
outside the table area are dropped. A full-frame roi costs nothing.

MediaPipe gives no persistent ID. Hands come back in the order MediaPipe
likes, which can change from frame to frame. tracker.py gives them stable IDs.
"""

import sys
from dataclasses import dataclass

import cv2
import numpy as np

from config import FULL_FRAME, Roi, roi_size_warning

INDEX_TIP = 8   # the point we send to the game

# Two hands count as the same hand when this share of the smaller hand's box
# lies inside the other's. Two real hands that touch overlap far less.
DUPLICATE_OVERLAP = 0.6


class DetectorError(RuntimeError):
    """The model cannot be loaded."""


@dataclass(frozen=True)
class Hand:
    landmarks: np.ndarray    # 21 x 3 (x, y, z). x, y: 0-1 in the image, (0, 0) top left.
                             # z: depth relative to the wrist, smaller is closer to the camera.
    handedness: str          # "Left" or "Right", as seen in the image (not mirrored)
    handedness_score: float  # 0-1, how sure MediaPipe is about left versus right.
                             # Not a measure of how good the position is.

    @property
    def box(self):
        """Bounding box of the 21 points: (left, top, right, bottom), 0-1."""
        x, y = self.landmarks[:, 0], self.landmarks[:, 1]
        return float(x.min()), float(y.min()), float(x.max()), float(y.max())

    @property
    def index_tip(self):
        """Index fingertip (x, y) in 0-1 image coordinates."""
        x, y, _ = self.landmarks[INDEX_TIP]
        return float(x), float(y)


def crop_to_frame(landmarks, roi):
    """Landmarks found in the roi crop -> full-frame coordinates (0-1, top left).

    landmarks: N x 3 (x, y, z) with x, y in 0-1 of the crop. roi: (x, y, w, h) of
    the crop in the full frame. z is MediaPipe's depth, on the scale of the image
    width, so it shrinks with the crop width too. Returns a new float32 array.
    """
    x, y, w, h = roi
    out = np.array(landmarks, dtype=np.float32, copy=True)
    out[:, 0] = x + out[:, 0] * w
    out[:, 1] = y + out[:, 1] * h
    if out.shape[1] > 2:
        out[:, 2] = out[:, 2] * w
    return out


def frame_to_crop(landmarks, roi):
    """The inverse of crop_to_frame (for tests and tools)."""
    x, y, w, h = roi
    out = np.array(landmarks, dtype=np.float32, copy=True)
    out[:, 0] = (out[:, 0] - x) / w
    out[:, 1] = (out[:, 1] - y) / h
    if out.shape[1] > 2:
        out[:, 2] = out[:, 2] / w
    return out


def inside(point, roi):
    """Is (x, y) in full-frame coordinates inside the roi (edges included)?"""
    x, y, w, h = roi
    return x <= point[0] <= x + w and y <= point[1] <= y + h


def _warn(message):
    print(f"Warning: {message}", file=sys.stderr)


def _overlap(a, b):
    """Share of the smaller box that lies inside the other box, 0 to 1."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return w * h / smaller if smaller > 0 else 0.0


def remove_duplicates(hands, threshold=DUPLICATE_OVERLAP):
    """Drops a hand that is almost entirely on top of a more confident one.

    The other hands keep their order.
    """
    keep = []
    for i, hand in enumerate(hands):
        duplicate = False
        for j, other in enumerate(hands):
            if i == j or _overlap(hand.box, other.box) < threshold:
                continue
            # the less confident one goes; on a tie the later one goes
            if (other.handedness_score, -j) > (hand.handedness_score, -i):
                duplicate = True
                break
        if not duplicate:
            keep.append(hand)
    return keep


class HandDetector:
    """Finds hands and their 21 landmarks in BGR frames."""

    def __init__(self, model_path, max_hands=4, *, roi=FULL_FRAME,
                 min_detection_confidence=0.5, min_presence_confidence=0.5,
                 min_tracking_confidence=0.5, landmarker=None, warn=_warn):
        """roi: the table area (config.Roi or (x, y, w, h)); FULL_FRAME: no crop.
        landmarker: a replacement for the MediaPipe object, for tests.
        """
        self.max_hands = max_hands
        self.roi = Roi(*roi)
        self._warn = warn
        self._checked_size = None    # frame size the roi was last checked for
        self._landmarker = landmarker
        self._mp = None
        if landmarker is not None:
            return
        # Imported here so that importing this module (and running the tests
        # with a fake landmarker) does not load MediaPipe.
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        self._mp = mp
        try:
            options = vision.HandLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=max_hands,
                min_hand_detection_confidence=min_detection_confidence,
                min_hand_presence_confidence=min_presence_confidence,
                min_tracking_confidence=min_tracking_confidence,
            )
            self._landmarker = vision.HandLandmarker.create_from_options(options)
        except Exception as e:   # MediaPipe raises plain RuntimeError / ValueError
            raise DetectorError(f"Cannot load the hand model {model_path}: {e}") from e

    def detect(self, image_bgr, timestamp_ms):
        """Returns the hands in this frame, possibly none, in full-frame coordinates.
        Timestamps must increase."""
        if self.roi.is_full:
            return remove_duplicates(self._run(image_bgr, timestamp_ms))
        height, width = image_bgr.shape[:2]
        left, top, w, h = self.roi.pixel_rect(width, height)
        if self._checked_size != (width, height):
            self._checked_size = (width, height)
            warning = roi_size_warning(self.roi, width, height)
            if warning:
                self._warn(warning)
        # The exact pixel rectangle, so the conversion matches the crop.
        crop_roi = (left / width, top / height, w / width, h / height)
        hands = []
        for hand in self._run(image_bgr[top:top + h, left:left + w], timestamp_ms):
            landmarks = crop_to_frame(hand.landmarks, crop_roi)
            if inside(landmarks[INDEX_TIP, :2], crop_roi):     # the area MediaPipe saw
                hands.append(Hand(landmarks, hand.handedness, hand.handedness_score))
        return remove_duplicates(hands)

    def _run(self, image_bgr, timestamp_ms):
        """MediaPipe on one image; landmarks in 0-1 of that image."""
        rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)    # also makes a crop contiguous
        if self._mp is not None:
            rgb = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._landmarker.detect_for_video(rgb, int(timestamp_ms))
        return self._to_hands(result)

    @staticmethod
    def _to_hands(result):
        hands = []
        for points, categories in zip(result.hand_landmarks, result.handedness):
            landmarks = np.array([(p.x, p.y, p.z) for p in points], dtype=np.float32)
            best = categories[0]
            hands.append(Hand(landmarks, best.category_name, float(best.score)))
        return hands

    def close(self):
        if self._landmarker is not None:
            self._landmarker.close()
            self._landmarker = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
