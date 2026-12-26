"""Hold-to-select: turns each hand's fingertip positions into events.

    detector = ActionDetector.from_config(config)
    for event in detector.update(timestamp_ms, hands):   # hands: id, x, y each
        event.name, event.hand_id, event.x, event.y, event.timestamp_ms

A camera above the table cannot tell a touch from a hover, so selection is
based on time: a finger held still for hold_seconds selects.

Per hand:
- A hold starts at an anchor point: the first position of the hand, or the
  position where the finger left the previous hold's circle.
- The hold stays valid while the fingertip is within hold_radius of the anchor
  (a point exactly on the radius counts as inside).
- hold_start_ms after the anchor was set: "hold_start" (at the anchor point).
  Games can use it to show a progress ring.
- hold_seconds after the anchor was set: "select", at the average of the
  fingertip positions during the hold. One select per hold: the finger must
  leave the circle before a new hold can start, at the point where it left.
- "hold_cancel" (at the anchor point) when a hold that already sent
  hold_start breaks before its select: the finger leaves the circle, or the
  hand is gone longer than hold_grace_ms. Never after a select.
- A hand missing for at most hold_grace_ms keeps its hold. This includes a gap
  between two timestamps of the same hand. A hand missing longer is
  forgotten.

Pure: no camera, no network, no clock. Time comes only from the timestamps
passed to update(); a frame whose timestamp is not newer than the previous
one is ignored.
"""

import math
from dataclasses import dataclass

SELECT = "select"
HOLD_START = "hold_start"
HOLD_CANCEL = "hold_cancel"

# Floating point: 0.53 - 0.5 is 0.030000000000000027, so "exactly on the
# radius" needs a tiny tolerance to count as inside.
_EPSILON = 1e-9


@dataclass(frozen=True)
class Event:
    name: str           # "hold_start", "select" or "hold_cancel"
    hand_id: int
    x: float
    y: float
    timestamp_ms: int


class _Hold:
    """The state of one hand."""

    def __init__(self, x, y, timestamp_ms):
        self.last_seen_ms = timestamp_ms
        self.start(x, y, timestamp_ms)

    def start(self, x, y, timestamp_ms):
        self.anchor = (x, y)
        self.anchor_ms = timestamp_ms
        self.sum_x, self.sum_y, self.count = x, y, 1
        self.started = False        # hold_start sent
        self.selected = False       # select sent; waiting for the finger to leave

    @property
    def average(self):
        return self.sum_x / self.count, self.sum_y / self.count


def _xy(hand):
    """(id, x, y) from a dict like messages.hand() makes, or an (id, x, y, ...) tuple."""
    if isinstance(hand, dict):
        return hand["id"], hand["x"], hand["y"]
    return hand[0], hand[1], hand[2]


class ActionDetector:
    def __init__(self, hold_seconds=1.0, hold_radius=0.03, hold_start_ms=200,
                 hold_grace_ms=300, enabled=True):
        if not hold_start_ms < hold_seconds * 1000:
            raise ValueError("hold_start_ms must be less than hold_seconds")
        self.hold_ms = hold_seconds * 1000
        self.hold_radius = hold_radius
        self.hold_start_ms = hold_start_ms
        self.hold_grace_ms = hold_grace_ms
        self.enabled = enabled
        self.reset()

    @classmethod
    def from_config(cls, config):
        return cls(hold_seconds=config.hold_seconds, hold_radius=config.hold_radius,
                   hold_start_ms=config.hold_start_ms, hold_grace_ms=config.hold_grace_ms,
                   enabled=config.actions_enabled)

    def reset(self):
        """Forget all hands and the last timestamp."""
        self._holds = {}            # hand id -> _Hold
        self._last_ms = None

    @property
    def hand_ids(self):
        """IDs of the hands currently remembered (visible or within the grace period)."""
        return set(self._holds)

    def update(self, timestamp_ms, hands):
        """Feed one frame. hands: the visible hands, each with id, x, y (0-1).
        Returns the events of this frame, in order.
        """
        if not self.enabled:
            return []
        if self._last_ms is not None and timestamp_ms <= self._last_ms:
            return []               # not newer than the last frame: ignore
        self._last_ms = timestamp_ms

        events = []
        seen = set()
        for hand in hands:
            hand_id, x, y = _xy(hand)
            if hand_id in seen:
                continue            # the same id twice in one frame: keep the first
            seen.add(hand_id)
            hold = self._holds.get(hand_id)
            if hold is not None and timestamp_ms - hold.last_seen_ms > self.hold_grace_ms:
                # Back after too long (or a gap in its timestamps): the old hold is lost.
                self._lose(hand_id, hold, timestamp_ms, events)
                hold = None
            if hold is None:
                hold = self._holds[hand_id] = _Hold(x, y, timestamp_ms)
            else:
                self._move(hand_id, hold, x, y, timestamp_ms, events)
            self._check_time(hand_id, hold, timestamp_ms, events)

        for hand_id, hold in list(self._holds.items()):
            if hand_id not in seen and timestamp_ms - hold.last_seen_ms > self.hold_grace_ms:
                self._lose(hand_id, hold, timestamp_ms, events)
        return events

    def _move(self, hand_id, hold, x, y, timestamp_ms, events):
        hold.last_seen_ms = timestamp_ms
        # Plain distance in 0-1 image coordinates, without correcting for the
        # image's aspect ratio: on a 16:9 image the circle is a bit wider than tall.
        distance = math.hypot(x - hold.anchor[0], y - hold.anchor[1])
        if distance <= self.hold_radius + _EPSILON:
            if not hold.selected:
                hold.sum_x += x
                hold.sum_y += y
                hold.count += 1
            return
        if hold.started and not hold.selected:
            events.append(Event(HOLD_CANCEL, hand_id, *hold.anchor, timestamp_ms))
        hold.start(x, y, timestamp_ms)          # left the circle: new anchor here

    def _check_time(self, hand_id, hold, timestamp_ms, events):
        if hold.selected:
            return
        held_ms = timestamp_ms - hold.anchor_ms
        if not hold.started and held_ms >= self.hold_start_ms:
            hold.started = True
            events.append(Event(HOLD_START, hand_id, *hold.anchor, timestamp_ms))
        if held_ms >= self.hold_ms:
            hold.selected = True
            events.append(Event(SELECT, hand_id, *hold.average, timestamp_ms))

    def _lose(self, hand_id, hold, timestamp_ms, events):
        if hold.started and not hold.selected:
            events.append(Event(HOLD_CANCEL, hand_id, *hold.anchor, timestamp_ms))
        del self._holds[hand_id]
