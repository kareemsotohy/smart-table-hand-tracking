"""Table area (roi): config validation, the crop <-> frame conversion and the detector crop."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from config import FULL_FRAME, ConfigError, Roi, load_config, roi_size_warning
from detector import INDEX_TIP, HandDetector, crop_to_frame, frame_to_crop, inside

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "hand_landmarker.task"
sys.path.insert(0, str(ROOT / "scripts"))

from roi_picker import rect_to_roi, roi_yaml  # noqa: E402

VALID = """\
source: 0
max_hands: 4
width: 1280
height: 720
fps: 30
hold_seconds: 1.0
hold_radius: 0.03
port: 8765
model_path: models/hand_landmarker.task
"""


def load(tmp_path, extra):
    p = tmp_path / "config.yaml"
    p.write_text(VALID + extra, encoding="utf-8")
    return load_config(p)


def problems(tmp_path, extra):
    with pytest.raises(ConfigError) as e:
        load(tmp_path, extra)
    return str(e.value)


# --- config ----------------------------------------------------------------------

def test_roi_defaults_to_the_full_frame(tmp_path):
    config = load(tmp_path, "")
    assert config.roi == FULL_FRAME == Roi(0, 0, 1, 1) and config.roi.is_full


def test_roi_is_read(tmp_path):
    config = load(tmp_path, "roi: {x: 0.1, y: 0.05, w: 0.8, h: 0.9}\n")
    assert config.roi == Roi(0.1, 0.05, 0.8, 0.9) and not config.roi.is_full


def test_roi_floating_point_edge_is_accepted_and_clipped(tmp_path):
    config = load(tmp_path, "roi: {x: 0.7, y: 0.1, w: 0.3, h: 0.9}\n")
    assert config.roi.x + config.roi.w <= 1.0 and config.roi.y + config.roi.h <= 1.0


@pytest.mark.parametrize("roi, message", [
    ("{x: -0.1, y: 0, w: 0.5, h: 0.5}", "'roi.x' must be 0 or more"),
    ("{x: 0, y: -0.2, w: 0.5, h: 0.5}", "'roi.y' must be 0 or more"),
    ("{x: 0, y: 0, w: 0, h: 0.5}", "'roi.w' must be more than 0"),
    ("{x: 0, y: 0, w: 0.5, h: -1}", "'roi.h' must be more than 0"),
    ("{x: 0.6, y: 0, w: 0.5, h: 0.5}", "x + w must be at most 1"),
    ("{x: 0, y: 0.5, w: 0.5, h: 0.6}", "y + h must be at most 1"),
    ("{x: 0, y: 0, w: 0.5}", "'roi' is missing 'h'"),
    ("{x: 0, y: 0, w: 0.5, h: 0.5, z: 1}", "unknown key 'z'"),
    ("{x: a, y: 0, w: 0.5, h: 0.5}", "'roi.x' must be a number"),
    ("{x: true, y: 0, w: 0.5, h: 0.5}", "'roi.x' must be a number"),
    ("[0, 0, 1, 1]", "'roi' must be x, y, w, h"),
])
def test_bad_roi_is_rejected_with_a_clear_message(tmp_path, roi, message):
    assert message in problems(tmp_path, f"roi: {roi}\n")


def test_roi_too_small_in_pixels_gives_a_warning():
    assert roi_size_warning(Roi(0, 0, 0.5, 0.5), 1280, 720) is None
    warning = roi_size_warning(Roi(0.4, 0.4, 0.1, 0.1), 1280, 720)
    assert "128x72 pixels" in warning and "100x100" in warning
    assert roi_size_warning(Roi(0, 0, 1, 1), 90, 120) is not None


def test_pixel_rect_stays_inside_the_frame():
    assert Roi(0, 0, 1, 1).pixel_rect(640, 480) == (0, 0, 640, 480)
    assert Roi(0.25, 0.5, 0.5, 0.25).pixel_rect(640, 480) == (160, 240, 320, 120)
    left, top, w, h = Roi(0.999, 0.999, 0.001, 0.001).pixel_rect(640, 480)
    assert w >= 1 and h >= 1 and left + w <= 640 and top + h <= 480


# --- the conversion ----------------------------------------------------------------

def test_crop_to_frame_examples():
    roi = (0.2, 0.1, 0.5, 0.8)
    points = np.array([[0, 0, 0.0], [1, 1, 0.0], [0.5, 0.5, -0.1]], dtype=np.float32)
    out = crop_to_frame(points, roi)
    np.testing.assert_allclose(out, [[0.2, 0.1, 0], [0.7, 0.9, 0], [0.45, 0.5, -0.05]],
                               atol=1e-6)
    np.testing.assert_allclose(points[2], [0.5, 0.5, -0.1], rtol=1e-6)   # input unchanged


def test_crop_frame_round_trip():
    rng = np.random.default_rng(1)
    for _ in range(200):
        x, y = rng.uniform(0, 0.5, 2)
        w, h = rng.uniform(0.05, 0.5, 2)
        crop = rng.uniform(-0.1, 1.1, (21, 3)).astype(np.float32)
        frame = crop_to_frame(crop, (x, y, w, h))
        np.testing.assert_allclose(frame_to_crop(frame, (x, y, w, h)), crop, atol=1e-5)
        np.testing.assert_allclose(crop_to_frame(frame_to_crop(frame, (x, y, w, h)),
                                                 (x, y, w, h)), frame, atol=1e-5)


def test_full_frame_conversion_changes_nothing():
    points = np.random.default_rng(2).uniform(0, 1, (21, 3)).astype(np.float32)
    np.testing.assert_array_equal(crop_to_frame(points, FULL_FRAME), points)


def test_inside_includes_the_edges():
    roi = Roi(0.2, 0.2, 0.5, 0.5)
    assert inside((0.2, 0.2), roi) and inside((0.7, 0.7), roi) and inside((0.4, 0.5), roi)
    assert not inside((0.19, 0.5), roi) and not inside((0.5, 0.71), roi)


# --- the detector crops, converts back and drops hands outside ----------------------

class FakeLandmarker:
    """Returns hands with the index fingertip at the given crop coordinates."""

    def __init__(self, *tips):
        self.tips = tips
        self.images = []

    def detect_for_video(self, image, timestamp_ms):
        self.images.append(image)
        landmarks, handedness = [], []
        for x, y in self.tips:
            points = [SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(21)]
            points[INDEX_TIP] = SimpleNamespace(x=x, y=y, z=-0.02)
            landmarks.append(points)
            handedness.append([SimpleNamespace(category_name="Right", score=0.9)])
        return SimpleNamespace(hand_landmarks=landmarks, handedness=handedness)

    def close(self):
        pass


def image(h=400, w=600):
    out = np.zeros((h, w, 3), np.uint8)
    out[:, :, 2] = np.arange(w, dtype=np.uint16)[None, :] % 256      # a column marker in red
    return out


def test_detector_gives_mediapipe_only_the_roi_and_converts_back():
    fake = FakeLandmarker((0.5, 0.5), (0.0, 1.0))
    detector = HandDetector(MODEL, roi=Roi(0.25, 0.25, 0.5, 0.5), landmarker=fake)
    hands = detector.detect(image(), 0)
    seen = fake.images[0]
    assert seen.shape == (200, 300, 3)                       # the crop only
    assert seen[0, 0, 0] == 150                              # starting at column 150 (RGB: red first)
    assert [tuple(round(v, 4) for v in h.index_tip) for h in hands] == [(0.5, 0.5), (0.25, 0.75)]
    assert hands[0].landmarks[0, :2].tolist() == pytest.approx([0.5, 0.5])   # palm too


def test_hands_whose_fingertip_is_outside_the_roi_are_dropped():
    # MediaPipe may place a fingertip a little outside its image.
    fake = FakeLandmarker((0.5, 0.5), (-0.05, 0.5), (0.5, 1.08))
    detector = HandDetector(MODEL, roi=Roi(0.25, 0.25, 0.5, 0.5), landmarker=fake)
    assert [h.index_tip for h in detector.detect(image(), 0)] == [pytest.approx((0.5, 0.5))]


def test_full_frame_roi_does_not_crop():
    fake = FakeLandmarker((1.02, 0.5))                       # kept, as before the roi existed
    detector = HandDetector(MODEL, landmarker=fake)
    hands = detector.detect(image(), 0)
    assert fake.images[0].shape == (400, 600, 3)
    assert hands[0].index_tip == pytest.approx((1.02, 0.5))


def test_detector_warns_once_about_a_tiny_roi():
    warnings = []
    fake = FakeLandmarker()
    detector = HandDetector(MODEL, roi=Roi(0, 0, 0.1, 0.1), landmarker=fake,
                            warn=warnings.append)
    for ts in range(3):
        detector.detect(image(), ts)
    assert len(warnings) == 1 and "60x40 pixels" in warnings[0]


def test_converted_coordinates_match_the_pixel_crop_even_when_rounded():
    # 0.333 of 640 px is 213.12 px; the crop starts at pixel 213 and the conversion
    # must use 213 / 640, not 0.333, or points move by a fraction of a pixel.
    fake = FakeLandmarker((0.0, 0.0))
    detector = HandDetector(MODEL, roi=Roi(0.333, 0.25, 0.5, 0.5), landmarker=fake)
    (hand,) = detector.detect(np.zeros((480, 640, 3), np.uint8), 0)
    assert hand.index_tip[0] * 640 == pytest.approx(213, abs=1e-3)


# --- roi_picker --------------------------------------------------------------------

def test_roi_picker_rounds_outwards_and_stays_inside():
    roi = rect_to_roi((128, 72, 1024, 576), 1280, 720)
    assert roi == Roi(0.1, 0.1, 0.8, 0.8)
    roi = rect_to_roi((100.7, 50.2, 1179.3, 669.8), 1280, 720)    # to the right/bottom edge
    assert roi.x + roi.w <= 1 and roi.y + roi.h <= 1
    assert roi.x * 1280 <= 100.7 and (roi.x + roi.w) * 1280 >= 1279.9
    with pytest.raises(ValueError):
        rect_to_roi((5, 5, 0, 10), 1280, 720)


def test_roi_picker_prints_valid_yaml(tmp_path):
    line = roi_yaml(Roi(0.105, 0.062, 0.79, 0.875))
    assert line == "roi: {x: 0.105, y: 0.062, w: 0.79, h: 0.875}"
    assert load(tmp_path, line + "\n").roi == Roi(0.105, 0.062, 0.79, 0.875)


def test_scripts_show_help():
    for script in ("roi_picker.py", "benchmark_hands.py"):
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--help"],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and "usage" in out.stdout


def test_benchmark_mosaic_keeps_the_size():
    from benchmark_hands import mosaic
    img = image(401, 601)
    out = mosaic(img, 2, 2)
    assert out.shape == img.shape
