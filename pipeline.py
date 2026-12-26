"""Runs one frame at a time through the whole pipeline.

    pipeline = Pipeline(video, detector, HandTracker(), smoother, actions, publisher)
    while (result := pipeline.step()) is not None:
        ...                       # preview, stats
    pipeline.finish()             # video ended: one last empty frame

Per frame: read -> detect -> track -> smooth -> map -> actions -> publish.
The game gets the mapped positions, and ActionDetector works on the same
positions, so an event is always where the game saw the finger.

While a network camera is down, the source returns frames with connected
False and no image: detection is skipped and the rest runs with no hands, so
holds are cancelled and the game gets empty frames. Stats leave those frames
out of FPS and stage times and count them separately.

All components are passed in, so tests can use fakes. Each needs only:
  source     read() -> Frame (image, timestamp_ms, index) or None at the end
  detector   detect(image, timestamp_ms) -> list of Hand
  tracker    update(hands, timestamp_ms, aspect) -> list of TrackedHand
  smoother   update(timestamp_ms, tracked) -> list of TrackedHand
  actions    update(timestamp_ms, game_hands) -> list of Event
  publisher  publish_frame(timestamp_ms, hands), publish_event(name, id, x, y, ts),
             client_count; or None to publish nothing (--no-publish)
"""

import math
import time
from dataclasses import dataclass

from mapping import map_hands

STAGES = ("detect", "track", "smooth", "map", "actions", "publish")


@dataclass(frozen=True)
class StepResult:
    frame: object           # capture.Frame
    tracked: list           # TrackedHand list before smoothing (raw fingertips)
    smoothed: list          # TrackedHand list after smoothing
    hands: list             # GameHand list: what the game got
    events: list            # actions.Event list of this frame
    stage_ms: dict          # stage name -> milliseconds
    delay_ms: float         # from read() returning to publishing done
    skipped: int            # source frames skipped since the previous one
    connected: bool = True  # False: the camera stream was down (no image)


class Pipeline:
    def __init__(self, source, detector, tracker, smoother, actions, publisher=None,
                 *, clock=time.perf_counter):
        self.source = source
        self.detector = detector
        self.tracker = tracker
        self.smoother = smoother
        self.actions = actions
        self.publisher = publisher
        self._clock = clock
        self._last_index = None
        self.last_timestamp_ms = None
        self.frames = 0                 # camera frames processed (not empty stream frames)
        self._aspect = 1.0              # width / height of the last image

    @property
    def client_count(self):
        return self.publisher.client_count if self.publisher is not None else 0

    def step(self):
        """Process one frame. Returns a StepResult, or None when the source has ended."""
        frame = self.source.read()
        if frame is None:
            return None
        clock = self._clock
        start = t = clock()
        stage_ms = {}

        def lap(name):
            nonlocal t
            now = clock()
            stage_ms[name] = (now - t) * 1000
            t = now

        ts = frame.timestamp_ms
        connected = getattr(frame, "connected", True) and frame.image is not None
        if connected:
            height, width = frame.image.shape[:2]
            self._aspect = width / height
            detected = self.detector.detect(frame.image, ts)
        else:
            detected = []               # stream down: no image, no hands
        lap("detect")
        tracked = self.tracker.update(detected, ts, aspect=self._aspect)
        lap("track")
        smoothed = self.smoother.update(ts, tracked)
        lap("smooth")
        hands = map_hands(smoothed)
        lap("map")
        events = self.actions.update(ts, hands)
        lap("actions")
        if self.publisher is not None:
            self.publisher.publish_frame(ts, hands)
            for e in events:
                self.publisher.publish_event(e.name, e.hand_id, e.x, e.y, e.timestamp_ms)
        lap("publish")

        skipped = 0
        if connected:
            if self._last_index is not None:
                skipped = max(frame.index - self._last_index - 1, 0)
            self._last_index = frame.index
            self.frames += 1
        self.last_timestamp_ms = ts
        return StepResult(frame, tracked, smoothed, hands, events, stage_ms,
                          (t - start) * 1000, skipped, connected)

    def finish(self):
        """The source ended: send one empty frame, so games know no hand is left.
        Its timestamp is 1 ms after the last frame (timestamps always increase).
        """
        if self.publisher is None:
            return
        ts = 0 if self.last_timestamp_ms is None else self.last_timestamp_ms + 1
        self.publisher.publish_frame(ts, [])


def _percentile(values, p):
    """The value below which p % of the values lie (nearest rank)."""
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)) - 1, 0)]


class Stats:
    """Collects StepResults and summarizes them every interval_seconds (0 = never)."""

    def __init__(self, interval_seconds, clock=time.perf_counter):
        self.interval_seconds = interval_seconds
        self._clock = clock
        self._results = []
        self._since = None

    def add(self, result, clients=None):
        """Add one frame. Returns the summary text when an interval is over, else None.
        clients: number of connected games, shown in the summary (None: not shown).
        """
        now = self._clock()
        if self._since is None:
            self._since = now
        self._results.append(result)
        if self.interval_seconds <= 0 or now - self._since < self.interval_seconds:
            return None
        text = self.summary(now - self._since, clients)
        self._results, self._since = [], now
        return text

    def summary(self, seconds, clients=None):
        down = sum(1 for r in self._results if not r.connected)
        results = [r for r in self._results if r.connected]
        n = len(results)
        if n == 0:
            return (f"--- camera stream down: {down} empty frames sent in {seconds:.1f} s"
                    if down else "no frames")
        lines = [f"--- {n} frames in {seconds:.1f} s: {n / seconds:.1f} FPS"
                 if seconds > 0 else f"--- {n} frames"]
        if down:
            lines[0] += f"   (+{down} empty frames while the stream was down)"
        lines.append("    ms per stage    avg    p95")
        for stage in STAGES:
            values = [r.stage_ms[stage] for r in results]
            lines.append(f"    {stage:<12} {sum(values) / n:6.1f} {_percentile(values, 95):6.1f}")
        delays = [r.delay_ms for r in results]
        lines.append(f"    {'delay':<12} {sum(delays) / n:6.1f} {_percentile(delays, 95):6.1f}"
                     "   (read() returned -> published; the camera's own delay is not included)")
        hands = [len(r.hands) for r in results]
        lines.append(f"    hands seen: average {sum(hands) / n:.1f}, most {max(hands)}   "
                     f"frames skipped: {sum(r.skipped for r in results)}"
                     + (f"   clients: {clients}" if clients is not None else ""))
        return "\n".join(lines)


class TimingCheck:
    """After `after_frames` frames, measures the time between frames once and
    returns check(...)'s warnings (config.check_timing)."""

    def __init__(self, check, after_frames=30):
        self.check = check
        self.after_frames = after_frames
        self._timestamps = []
        self.done = False

    def add(self, timestamp_ms, connected=True):
        """Returns a list of warnings once (possibly empty), None before and after.
        Frames sent while the stream was down are not camera frames: pass
        connected=False and they are left out."""
        if self.done or not connected:
            return None
        self._timestamps.append(timestamp_ms)
        if len(self._timestamps) <= self.after_frames:
            return None
        self.done = True
        ts = self._timestamps
        interval = (ts[-1] - ts[0]) / (len(ts) - 1)
        return self.check(interval)
