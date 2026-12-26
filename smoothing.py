"""Steadies each hand's index fingertip with a One Euro filter.

    smoother = HandSmoother.from_config(config)
    smoothed = smoother.update(timestamp_ms, tracker.update(...))   # TrackedHand list

The One Euro filter (Casiez, Roussel and Vogel, CHI 2012) is a low-pass filter
whose cutoff frequency rises with speed: a still finger is smoothed strongly
(no jitter), a moving finger only a little (little lag).

    cutoff = min_cutoff + beta * |speed|

- min_cutoff (Hz): smoothing when still. Lower: steadier, but slower to settle.
- beta: how fast the smoothing lets go as the finger speeds up. Higher: less
  lag when moving, a bit more jitter during movement.
- d_cutoff (Hz): smoothing of the speed estimate itself. 1 Hz is the usual value.

Units here are 0-1 image coordinates per second, not pixels. Most examples
online work in pixels, where beta is around 0.007. A speed of 1 image width per
second is about 1280 px/s on a 1280-wide image, so a pixel-unit beta
corresponds to roughly beta * 1280 in our units (0.007 -> about 9).

Default values: min_cutoff 1.0, beta 10, d_cutoff 1.0. Chosen by a grid search
on generated finger paths (noise of 0.003 = about 4 px at 1280 wide, see
docs/architecture.md for the full table). At 30 FPS they give:
- still finger: jitter (standard deviation) down to about 30 % (variance about 9 %)
- moving at 0.3 / 1.0 image width per second: about 25 / 11 ms behind
- a sudden jump of 0.3: within 0.01 of the new place after about 67 ms (2 frames)
A lower min_cutoff (0.5) is steadier when still but makes very slow movements
lag more (the lag at almost no speed is 1 / (2 pi min_cutoff): 160 ms at 1.0,
320 ms at 0.5). A higher beta lags less but lets more jitter through while
moving. Tune on the real camera with scripts/tune_smoothing.py.

Time comes from the frames' timestamp_ms, never the wall clock.
"""

import math
from dataclasses import dataclass, replace

from detector import INDEX_TIP

DEFAULT_MIN_CUTOFF = 1.0
DEFAULT_BETA = 10.0
DEFAULT_D_CUTOFF = 1.0
DEFAULT_RESET_MS = 300


def _check_parameters(min_cutoff, beta, d_cutoff):
    if not min_cutoff > 0:
        raise ValueError(f"min_cutoff must be more than 0, got {min_cutoff}")
    if not beta >= 0:
        raise ValueError(f"beta must be 0 or more, got {beta}")
    if not d_cutoff > 0:
        raise ValueError(f"d_cutoff must be more than 0, got {d_cutoff}")


def _alpha(cutoff, dt):
    """Smoothing factor of a first-order low-pass filter for this cutoff (Hz) and step (s)."""
    tau = 1.0 / (2 * math.pi * cutoff)
    return 1.0 / (1.0 + tau / dt)


class OneEuroFilter:
    """One Euro filter for a single value. Times in seconds."""

    def __init__(self, min_cutoff=DEFAULT_MIN_CUTOFF, beta=DEFAULT_BETA,
                 d_cutoff=DEFAULT_D_CUTOFF):
        _check_parameters(min_cutoff, beta, d_cutoff)
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.reset()

    def reset(self):
        self.value = None       # last filtered value
        self.speed = 0.0        # filtered speed, units per second
        self.t = None           # time of the last sample, seconds

    def __call__(self, x, t):
        """Filter sample x taken at time t (seconds). Returns the filtered value.
        A sample that is not newer than the last one returns the last value unchanged.
        """
        if self.value is None:
            self.value, self.t = x, t
            return x
        dt = t - self.t
        if dt <= 0:
            return self.value
        speed = (x - self.value) / dt
        self.speed += _alpha(self.d_cutoff, dt) * (speed - self.speed)
        cutoff = self.min_cutoff + self.beta * abs(self.speed)
        self.value += _alpha(cutoff, dt) * (x - self.value)
        self.t = t
        return self.value


@dataclass
class _HandState:
    fx: OneEuroFilter
    fy: OneEuroFilter
    last_ms: int        # timestamp of the last sample used
    x: float            # last smoothed position
    y: float


class HandSmoother:
    """Smooths the index fingertip (landmark 8) of each tracked hand.

    One filter pair (x and y) per hand id. Only the fingertip changes; the
    other landmarks and the hand's id, handedness and score are kept.

    - A hand missing for more than reset_ms, or a gap of more than reset_ms
      between two samples of the same hand, starts again from the raw position
      (no gliding from where the hand was before). Its old state is deleted.
    - A sample whose timestamp is not newer than the hand's last one is ignored:
      the hand is returned with its previous smoothed fingertip.
    - enabled=False returns the hands unchanged.
    """

    def __init__(self, min_cutoff=DEFAULT_MIN_CUTOFF, beta=DEFAULT_BETA,
                 d_cutoff=DEFAULT_D_CUTOFF, reset_ms=DEFAULT_RESET_MS, enabled=True):
        _check_parameters(min_cutoff, beta, d_cutoff)
        if not reset_ms >= 0:
            raise ValueError(f"reset_ms must be 0 or more, got {reset_ms}")
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.reset_ms = reset_ms
        self.enabled = enabled
        self._states = {}       # hand id -> _HandState

    @classmethod
    def from_config(cls, config):
        return cls(config.smoothing_min_cutoff, config.smoothing_beta,
                   config.smoothing_d_cutoff, config.smoothing_reset_ms,
                   config.smoothing_enabled)

    def set_parameters(self, min_cutoff=None, beta=None, d_cutoff=None):
        """Change filter parameters, also for hands already being smoothed."""
        min_cutoff = self.min_cutoff if min_cutoff is None else min_cutoff
        beta = self.beta if beta is None else beta
        d_cutoff = self.d_cutoff if d_cutoff is None else d_cutoff
        _check_parameters(min_cutoff, beta, d_cutoff)
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        for state in self._states.values():
            for f in (state.fx, state.fy):
                f.min_cutoff, f.beta, f.d_cutoff = min_cutoff, beta, d_cutoff

    def reset(self):
        """Forget all hands."""
        self._states.clear()

    @property
    def hand_ids(self):
        """Ids of the hands that currently have filter state."""
        return set(self._states)

    def update(self, timestamp_ms, hands):
        """Smooth one frame. hands: TrackedHand list from HandTracker.update.
        Returns a new TrackedHand list in the same order.
        """
        if not self.enabled:
            return list(hands)
        out = [self._smooth(timestamp_ms, th) for th in hands]
        # Forget hands that have been gone for longer than reset_ms.
        for hand_id in [i for i, s in self._states.items()
                        if timestamp_ms - s.last_ms > self.reset_ms]:
            del self._states[hand_id]
        return out

    def _smooth(self, timestamp_ms, tracked):
        raw_x, raw_y = tracked.hand.index_tip
        if not (math.isfinite(raw_x) and math.isfinite(raw_y)):
            return tracked      # never feed NaN into a filter; mapping drops it
        state = self._states.get(tracked.id)
        if state is not None and timestamp_ms - state.last_ms > self.reset_ms:
            state = None        # gap too long: start again at the raw position
        if state is None:
            state = _HandState(self._new_filter(), self._new_filter(),
                               timestamp_ms, raw_x, raw_y)
            state.fx(raw_x, timestamp_ms / 1000)
            state.fy(raw_y, timestamp_ms / 1000)
            self._states[tracked.id] = state
        elif timestamp_ms > state.last_ms:
            t = timestamp_ms / 1000
            state.x, state.y = state.fx(raw_x, t), state.fy(raw_y, t)
            state.last_ms = timestamp_ms
        # else: not newer than the last sample, keep the previous smoothed point
        return _with_index_tip(tracked, state.x, state.y)

    def _new_filter(self):
        return OneEuroFilter(self.min_cutoff, self.beta, self.d_cutoff)


def _with_index_tip(tracked, x, y):
    """Copy of a TrackedHand with the index fingertip moved to (x, y)."""
    landmarks = tracked.hand.landmarks.copy()
    landmarks[INDEX_TIP, 0] = x
    landmarks[INDEX_TIP, 1] = y
    return replace(tracked, hand=replace(tracked.hand, landmarks=landmarks))
