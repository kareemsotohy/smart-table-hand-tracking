from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from detector import INDEX_TIP, DetectorError, Hand, HandDetector, remove_duplicates

MODEL = Path(__file__).resolve().parent.parent / "models" / "hand_landmarker.task"


def fake_result(*hands):
    """hands: (x, y, label, score) of the index fingertip; other points sit at 0.5."""
    landmarks, handedness = [], []
    for x, y, label, score in hands:
        points = [SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(21)]
        points[INDEX_TIP] = SimpleNamespace(x=x, y=y, z=-0.02)
        landmarks.append(points)
        # MediaPipe lists categories best first
        handedness.append([SimpleNamespace(category_name=label, score=score),
                           SimpleNamespace(category_name="Other", score=1 - score)])
    return SimpleNamespace(hand_landmarks=landmarks, handedness=handedness)


class FakeLandmarker:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.closed = False

    def detect_for_video(self, image, timestamp_ms):
        self.calls.append((image, timestamp_ms))
        return self.results.pop(0)

    def close(self):
        self.closed = True


def blank(h=48, w=64):
    return np.zeros((h, w, 3), dtype=np.uint8)


def test_no_hands_gives_empty_list():
    detector = HandDetector(MODEL, landmarker=FakeLandmarker(fake_result()))
    assert detector.detect(blank(), 0) == []


def test_hand_has_landmarks_handedness_and_index_tip():
    detector = HandDetector(MODEL, landmarker=FakeLandmarker(fake_result((0.42, 0.63, "Left", 0.94))))
    (hand,) = detector.detect(blank(), 0)
    assert hand.landmarks.shape == (21, 3)
    assert hand.handedness == "Left"
    assert hand.handedness_score == pytest.approx(0.94)
    assert hand.index_tip == pytest.approx((0.42, 0.63))


def test_several_hands_keep_mediapipe_order():
    result = fake_result((0.1, 0.2, "Left", 0.9), (0.8, 0.7, "Right", 0.8))
    hands = HandDetector(MODEL, landmarker=FakeLandmarker(result)).detect(blank(), 0)
    assert [h.handedness for h in hands] == ["Left", "Right"]
    assert hands[1].index_tip == pytest.approx((0.8, 0.7))


def test_image_goes_to_mediapipe_as_rgb_with_timestamp():
    fake = FakeLandmarker(fake_result())
    image = blank()
    image[:, :] = (10, 20, 30)   # BGR
    HandDetector(MODEL, landmarker=fake).detect(image, 1234)
    sent, timestamp = fake.calls[0]
    assert tuple(sent[0, 0]) == (30, 20, 10)
    assert timestamp == 1234


def test_close_closes_landmarker_and_is_repeatable():
    fake = FakeLandmarker()
    with HandDetector(MODEL, landmarker=fake):
        pass
    assert fake.closed
    HandDetector(MODEL, landmarker=fake).close()


def test_hand_is_immutable():
    hand = Hand(np.zeros((21, 3), dtype=np.float32), "Left", 0.5)
    with pytest.raises(Exception):
        hand.handedness = "Right"


def test_missing_model_file_raises_detector_error(tmp_path):
    pytest.importorskip("mediapipe")
    with pytest.raises(DetectorError):
        HandDetector(tmp_path / "missing.task")


def test_real_model_loads_and_finds_no_hand_in_blank_image():
    pytest.importorskip("mediapipe")
    with HandDetector(MODEL, max_hands=4) as detector:
        for t in (0, 33, 66):
            assert detector.detect(blank(240, 320), t) == []


def hand_in_box(left, top, right, bottom, score=0.9, label="Left"):
    """A hand whose 21 points fill the box (corners included)."""
    xs = np.linspace(left, right, 21)
    ys = np.where(np.arange(21) % 2 == 0, top, bottom)   # alternate top and bottom edge
    return Hand(np.stack([xs, ys, np.zeros(21)], axis=1).astype(np.float32), label, score)


def test_same_hand_reported_twice_keeps_the_more_confident_one():
    a = hand_in_box(0.2, 0.2, 0.5, 0.7, score=0.8)
    b = hand_in_box(0.22, 0.18, 0.52, 0.72, score=0.95)
    assert remove_duplicates([a, b]) == [b]
    assert remove_duplicates([b, a]) == [b]


def test_duplicate_with_equal_scores_keeps_the_first():
    a = hand_in_box(0.2, 0.2, 0.5, 0.7)
    b = hand_in_box(0.21, 0.2, 0.5, 0.7)
    assert remove_duplicates([a, b]) == [a]


def test_small_box_inside_a_big_one_is_a_duplicate():
    big = hand_in_box(0.2, 0.2, 0.6, 0.8, score=0.9)
    small = hand_in_box(0.3, 0.3, 0.5, 0.7, score=0.7)
    assert remove_duplicates([big, small]) == [big]


def test_two_separate_hands_are_kept_in_order():
    a = hand_in_box(0.1, 0.2, 0.3, 0.6)
    b = hand_in_box(0.6, 0.2, 0.9, 0.6)
    assert remove_duplicates([a, b]) == [a, b]


def test_touching_hands_with_small_overlap_are_both_kept():
    a = hand_in_box(0.2, 0.2, 0.5, 0.7)
    b = hand_in_box(0.45, 0.2, 0.75, 0.7)   # overlaps about 17% of a box
    assert remove_duplicates([a, b]) == [a, b]


def test_detect_removes_the_duplicate():
    # two detections of the same fingertip area: the fake gives identical boxes
    detector = HandDetector(MODEL, landmarker=FakeLandmarker(
        fake_result((0.42, 0.63, "Left", 0.7), (0.42, 0.63, "Right", 0.95))))
    (hand,) = detector.detect(blank(), 0)
    assert hand.handedness == "Right"
