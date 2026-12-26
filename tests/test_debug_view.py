import numpy as np
import pytest

from debug_view import FpsMeter, draw_hands
from detector import Hand


def hand_at(x, y):
    points = np.full((21, 3), 0.5, dtype=np.float32)
    points[:, 0] += np.linspace(-0.1, 0.1, 21)
    points[8] = (x, y, 0.0)
    return Hand(points, "Right", 0.9)


def blank():
    return np.zeros((120, 160, 3), dtype=np.uint8)


def test_draw_hands_marks_the_image():
    image = blank()
    draw_hands(image, [hand_at(0.3, 0.3)])
    assert image.any()


def test_no_hands_draws_nothing():
    image = blank()
    draw_hands(image, [])
    assert not image.any()


def test_two_hands_use_different_colours():
    a, b = blank(), blank()
    draw_hands(a, [hand_at(0.3, 0.3)], ids=[1])
    draw_hands(b, [hand_at(0.3, 0.3)], ids=[2])
    assert not np.array_equal(a, b)


def test_hand_at_the_image_edge_does_not_crash():
    draw_hands(blank(), [hand_at(0.0, 0.0), hand_at(1.0, 1.0)])


def test_fps_meter():
    meter = FpsMeter()
    assert meter.tick(0.0) == 0.0
    assert meter.tick(0.1) == pytest.approx(10.0)
    assert meter.tick(0.2) == pytest.approx(10.0)
    # frames older than one second drop out
    assert meter.tick(5.0) == 0.0


def test_preview_draws_the_roi_and_a_disconnected_banner():
    from types import SimpleNamespace

    import numpy as np

    from config import Roi
    from debug_view import BANNER_COLOR, ROI_COLOR, blank_image, draw_pipeline

    result = SimpleNamespace(tracked=[], hands=[], connected=True)
    image = draw_pipeline(np.zeros((200, 400, 3), np.uint8), result, 30.0,
                          roi=Roi(0.25, 0.25, 0.5, 0.5))
    assert tuple(image[50, 200]) == ROI_COLOR             # top edge of the rectangle
    assert tuple(image[100, 200]) != BANNER_COLOR
    untouched = draw_pipeline(np.zeros((200, 400, 3), np.uint8), result, 30.0, roi=Roi())
    assert not untouched[50:, :].any()                    # full frame: no rectangle

    down = SimpleNamespace(tracked=[], hands=[], connected=False)
    image = draw_pipeline(blank_image((400, 200)), down, 0.0)
    assert tuple(image[100, 5]) == BANNER_COLOR           # banner across the middle
    assert blank_image(None).shape == (720, 1280, 3)
