"""Fingertip smoothing tests with generated finger paths. No camera, no sleeping.

The bounds are looser than the measured values (docs/architecture.md, "Smoothing"),
so a small change of the defaults does not break them, but a wrong filter does.
"""

import math
import random
import statistics

import numpy as np
import pytest

from config import load_config
from detector import INDEX_TIP, Hand
from smoothing import HandSmoother, OneEuroFilter
from tracker import TrackedHand

NOISE = 0.003   # standard deviation of the generated jitter, 0-1 units (about 4 px at 1280)


def tracked(hand_id, x, y, score=0.9):
    """A TrackedHand whose index fingertip is (x, y). The other landmarks are elsewhere."""
    landmarks = np.tile([0.5, 0.6, 0.0], (21, 1)).astype(np.float32)
    landmarks[:, 0] += np.arange(21) * 0.001          # all different, to see that they stay
    landmarks[INDEX_TIP] = [x, y, -0.05]
    return TrackedHand(hand_id, Hand(landmarks, "Left", score))


def tip(th):
    return th.hand.index_tip


def run_path(smoother, xs, fps=30, y=0.5, hand_id=1):
    """Feed x positions at a fixed frame rate. Returns the smoothed x values."""
    out = []
    for i, x in enumerate(xs):
        [th] = smoother.update(round(i * 1000 / fps), [tracked(hand_id, x, y)])
        out.append(tip(th)[0])
    return out


def noisy(values, seed):
    rng = random.Random(seed)
    return [v + rng.gauss(0, NOISE) for v in values]


# --- One Euro filter on one value ----------------------------------------

def test_filter_first_sample_passes_through():
    assert OneEuroFilter()(0.37, 5.0) == 0.37


def test_filter_constant_input_stays_constant():
    f = OneEuroFilter()
    assert all(f(0.25, i / 30) == 0.25 for i in range(50))


def test_filter_ignores_samples_that_are_not_newer():
    f = OneEuroFilter()
    f(0.2, 1.0)
    v = f(0.3, 1.1)
    assert f(0.9, 1.1) == v and f(0.9, 1.0) == v


@pytest.mark.parametrize("kwargs, message", [
    ({"min_cutoff": 0}, "min_cutoff must be more than 0"),
    ({"beta": -1}, "beta must be 0 or more"),
    ({"d_cutoff": 0}, "d_cutoff must be more than 0"),
])
def test_filter_rejects_bad_parameters(kwargs, message):
    with pytest.raises(ValueError, match=message):
        OneEuroFilter(**kwargs)


# --- quality with the default parameters ---------------------------------

@pytest.mark.parametrize("fps, max_ratio", [(30, 0.45), (15, 0.6)])   # measured 0.30, 0.43
@pytest.mark.parametrize("seed", range(3))
def test_still_noisy_point_is_much_steadier(fps, max_ratio, seed):
    raw = noisy([0.5] * (3 * fps), seed)
    smoothed = run_path(HandSmoother(), raw, fps)
    skip = fps // 2     # the filter starts at the first (noisy) sample
    ratio = statistics.pstdev(smoothed[skip:]) / statistics.pstdev(raw[skip:])
    # standard deviation under 45 % / 60 % means variance under 20 % / 36 %
    assert ratio < max_ratio, f"jitter only reduced to {ratio:.0%} at {fps} FPS"


@pytest.mark.parametrize("fps", [30, 15])
@pytest.mark.parametrize("speed, max_lag_ms", [(0.3, 50), (1.0, 30)])
def test_fast_movement_is_followed_with_small_lag(fps, speed, max_lag_ms):
    # measured: 25 / 11 ms at 30 FPS, 32 / 14 ms at 15 FPS (0.3 / 1.0 width per second)
    still = [0.1] * (fps // 2)
    moving = [0.1 + speed * i / fps for i in range(1, int(0.8 * fps / speed) + 1)]  # to 0.9
    true = still + moving
    smoothed = run_path(HandSmoother(), noisy(true, seed=1), fps)
    after = len(still) + fps // 3       # give the filter 1/3 s to pick up the speed
    lags = [(true[i] - smoothed[i]) / speed * 1000 for i in range(after, len(true))]
    assert statistics.mean(lags) < max_lag_ms, f"{statistics.mean(lags):.0f} ms behind"
    assert max(abs(true[i] - smoothed[i]) for i in range(after, len(true))) < 0.03


@pytest.mark.parametrize("fps, max_ms", [(30, 150), (15, 200)])    # measured 67, 67 ms
def test_step_change_catches_up_quickly(fps, max_ms):
    true = [0.2] * fps + [0.5] * (2 * fps)
    smoothed = run_path(HandSmoother(), noisy(true, seed=2), fps)
    settled = next(i for i in range(fps, len(true))
                   if all(abs(s - 0.5) < 0.01 for s in smoothed[i:]))
    assert (settled - fps) * 1000 / fps <= max_ms


def test_slow_drift_is_not_frozen():
    # A finger sliding very slowly must still arrive: no dead zone.
    true = [0.4 + 0.05 * i / 30 for i in range(60)] + [0.5] * 30      # 0.05 width/s, then still
    smoothed = run_path(HandSmoother(), true)
    assert abs(smoothed[-1] - 0.5) < 0.002


# --- behaviour ----------------------------------------------------------------

def test_disabled_passes_hands_through_unchanged():
    smoother = HandSmoother(enabled=False)
    for ts, x in [(0, 0.1), (33, 0.9), (66, 0.1)]:
        hands = [tracked(1, x, 0.5), tracked(2, 1 - x, 0.5)]
        assert smoother.update(ts, hands) == hands
    assert smoother.hand_ids == set()


def test_only_the_index_fingertip_changes():
    smoother = HandSmoother()
    smoother.update(0, [tracked(4, 0.2, 0.3)])
    original = tracked(4, 0.6, 0.7, score=0.75)
    before = original.hand.landmarks.copy()
    [out] = smoother.update(33, [original])
    assert out.id == 4 and out.hand.handedness == "Left" and out.hand.handedness_score == 0.75
    assert 0.2 < tip(out)[0] < 0.6 and 0.3 < tip(out)[1] < 0.7
    others = [i for i in range(21) if i != INDEX_TIP]
    assert np.array_equal(out.hand.landmarks[others], before[others])
    assert out.hand.landmarks[INDEX_TIP, 2] == before[INDEX_TIP, 2]      # z untouched
    assert np.array_equal(original.hand.landmarks, before)               # input not modified


def test_first_frame_of_a_hand_is_its_raw_position():
    [out] = HandSmoother().update(1000, [tracked(1, 0.83, 0.12)])
    assert tip(out) == pytest.approx((0.83, 0.12))


def test_output_keeps_the_input_order():
    smoother = HandSmoother()
    out = smoother.update(0, [tracked(3, 0.1, 0.1), tracked(1, 0.9, 0.9)])
    assert [t.id for t in out] == [3, 1]


def test_two_hands_are_independent():
    xs_a = noisy([0.3] * 30, seed=3)
    xs_b = noisy([0.2 + 0.02 * i for i in range(30)], seed=4)
    alone_b = run_path(HandSmoother(), xs_b, hand_id=2)

    together = HandSmoother()
    both_b = []
    for i, (a, b) in enumerate(zip(xs_a, xs_b)):
        out = together.update(round(i * 1000 / 30), [tracked(1, a, 0.5), tracked(2, b, 0.5)])
        both_b.append(tip(out[1])[0])
    assert both_b == pytest.approx(alone_b)


def test_reset_after_a_long_gap_starts_at_the_new_raw_position():
    smoother = HandSmoother()               # reset_ms 300
    run_path(smoother, [0.2] * 30)          # hand 1 at 0.2 until t = 967 ms
    [out] = smoother.update(967 + 301, [tracked(1, 0.8, 0.5)])
    assert tip(out)[0] == pytest.approx(0.8)            # no glide from 0.2


def test_reset_when_the_hand_is_missing_in_frames_in_between():
    smoother = HandSmoother(reset_ms=300)
    smoother.update(0, [tracked(1, 0.2, 0.5)])
    for ts in range(33, 400, 33):               # other hand only, for 396 ms
        smoother.update(ts, [tracked(2, 0.5, 0.5)])
    [out] = smoother.update(429, [tracked(1, 0.8, 0.5)])
    assert tip(out)[0] == pytest.approx(0.8)


def test_gap_shorter_than_reset_keeps_filtering():
    smoother = HandSmoother()
    run_path(smoother, [0.2] * 30)
    [out] = smoother.update(967 + 300, [tracked(1, 0.8, 0.5)])     # exactly reset_ms: keep
    assert 0.2 < tip(out)[0] < 0.8
    [out] = smoother.update(967 + 300 + 200, [tracked(1, 0.8, 0.5)])
    assert tip(out)[0] < 0.8


def test_short_missing_period_keeps_filtering():
    smoother = HandSmoother()
    smoother.update(0, [tracked(1, 0.2, 0.5)])
    for ts in (33, 66, 99, 132):
        smoother.update(ts, [])
    assert smoother.hand_ids == {1}
    [out] = smoother.update(165, [tracked(1, 0.21, 0.5)])
    assert 0.2 < tip(out)[0] < 0.21


@pytest.mark.parametrize("bad_ts", [100, 99, 0])
def test_out_of_order_timestamps_are_ignored(bad_ts):
    reference, smoother = HandSmoother(), HandSmoother()
    for s in (reference, smoother):
        s.update(0, [tracked(1, 0.2, 0.5)])
        [last] = s.update(100, [tracked(1, 0.3, 0.5)])
    [out] = smoother.update(bad_ts, [tracked(1, 0.9, 0.9)])
    assert tip(out) == tip(last)                        # previous smoothed point
    [a] = reference.update(133, [tracked(1, 0.35, 0.5)])
    [b] = smoother.update(133, [tracked(1, 0.35, 0.5)])
    assert tip(a) == tip(b)                              # as if it never came


def test_state_is_removed_for_lost_hands():
    smoother = HandSmoother(reset_ms=300)
    smoother.update(0, [tracked(1, 0.2, 0.5), tracked(2, 0.8, 0.5)])
    smoother.update(300, [tracked(2, 0.8, 0.5)])
    assert smoother.hand_ids == {1, 2}          # exactly reset_ms: not yet
    smoother.update(301, [tracked(2, 0.8, 0.5)])
    assert smoother.hand_ids == {2}
    smoother.update(1000, [])
    assert smoother.hand_ids == set()


def test_reset_forgets_everything():
    smoother = HandSmoother()
    smoother.update(0, [tracked(1, 0.2, 0.5)])
    smoother.reset()
    assert smoother.hand_ids == set()
    [out] = smoother.update(33, [tracked(1, 0.8, 0.5)])
    assert tip(out)[0] == pytest.approx(0.8)


def test_reset_ms_zero_never_filters_across_frames():
    smoother = HandSmoother(reset_ms=0)
    for ts, x in [(0, 0.2), (33, 0.8), (66, 0.3)]:
        [out] = smoother.update(ts, [tracked(1, x, 0.5)])
        assert tip(out)[0] == pytest.approx(x)


def test_nan_fingertip_passes_through_and_does_not_break_the_filter():
    smoother = HandSmoother()
    smoother.update(0, [tracked(1, 0.2, 0.5)])
    [out] = smoother.update(33, [tracked(1, math.nan, 0.5)])
    assert math.isnan(tip(out)[0])
    [out] = smoother.update(66, [tracked(1, 0.2, 0.5)])
    assert tip(out)[0] == pytest.approx(0.2)


def test_set_parameters_applies_to_hands_already_tracked():
    smoother = HandSmoother()
    smoother.update(0, [tracked(1, 0.2, 0.5)])
    smoother.set_parameters(min_cutoff=1000.0, beta=0.0)   # practically no smoothing
    [out] = smoother.update(33, [tracked(1, 0.8, 0.5)])
    assert tip(out)[0] == pytest.approx(0.8, abs=0.01)
    with pytest.raises(ValueError):
        smoother.set_parameters(beta=-1)


@pytest.mark.parametrize("kwargs", [{"min_cutoff": -1}, {"reset_ms": -1}])
def test_smoother_rejects_bad_parameters(kwargs):
    with pytest.raises(ValueError):
        HandSmoother(**kwargs)


def test_from_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("source: 0\nmax_hands: 4\nwidth: 1280\nheight: 720\nfps: 30\n"
                    "hold_seconds: 1.0\nhold_radius: 0.03\nport: 8765\n"
                    "model_path: models/hand_landmarker.task\n"
                    "smoothing_enabled: false\nsmoothing_min_cutoff: 0.5\n"
                    "smoothing_beta: 3\nsmoothing_d_cutoff: 2\nsmoothing_reset_ms: 500\n",
                    encoding="utf-8")
    s = HandSmoother.from_config(load_config(path))
    assert (s.enabled, s.min_cutoff, s.beta, s.d_cutoff, s.reset_ms) == (False, 0.5, 3.0, 2.0, 500)
