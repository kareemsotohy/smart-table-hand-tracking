"""Network cameras (no network needed), source parsing, max_hands, 8 hands, clean shutdown."""

import threading
import time

import cv2
import numpy as np
import pytest

from capture import (FFMPEG_LOW_LATENCY, FFMPEG_OPTIONS_VAR, Backoff, CaptureError, Frame,
                     VideoSource, set_ffmpeg_options)
from config import ConfigError, load_config, redact_source, source_kind
from detector import Hand
from pipeline import Pipeline, Stats
from tracker import HandTracker, best_assignment

URL = "rtsp://user:secret@192.168.1.20:554/stream1"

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


def load(tmp_path, text):
    p = tmp_path / "config.yaml"
    p.write_text(text, encoding="utf-8")
    return load_config(p)


def with_line(key, value):
    lines = [f"{key}: {value}" if line.startswith(f"{key}:") else line
             for line in VALID.splitlines()]
    if not any(line.startswith(f"{key}:") for line in VALID.splitlines()):
        lines.append(f"{key}: {value}")
    return "\n".join(lines) + "\n"


# --- source types -------------------------------------------------------------------

@pytest.mark.parametrize("source, kind", [
    (0, "camera"), (3, "camera"),
    ("recordings/top.mp4", "file"), ("C:/videos/a b.avi", "file"),
    ("rtsp://192.168.1.20:554/stream1", "stream"), ("RTSP://cam/live", "stream"),
    ("rtsps://cam/live", "stream"), ("http://192.168.1.21:8080/video", "stream"),
    ("https://example.org/cam.mjpg", "stream"), ("  rtsp://cam/x  ", "stream"),
    ("rtspfile.mp4", "file"), ("http_video.mp4", "file"),
])
def test_source_kind(source, kind):
    assert source_kind(source) == kind


def test_config_keeps_urls_and_resolves_files(tmp_path):
    config = load(tmp_path, with_line("source", URL))
    assert config.source == URL                        # not turned into a path
    config = load(tmp_path, with_line("source", "recordings/top.mp4"))
    assert config.source == str((tmp_path / "recordings" / "top.mp4").resolve())
    assert load(tmp_path, VALID).source == 0


def test_a_broken_url_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="looks like a URL"):
        load(tmp_path, with_line("source", "rtsp:/192.168.1.20/stream"))


def test_the_password_is_not_printed():
    assert redact_source(URL) == "rtsp://user:***@192.168.1.20:554/stream1"
    assert redact_source("rtsp://user:p@ss@host/x") == "rtsp://user:***@host/x"
    assert redact_source("rtsp://host:554/x") == "rtsp://host:554/x"
    assert redact_source(0) == 0 and redact_source("a.mp4") == "a.mp4"
    assert "secret" not in VideoSource(URL).description


# --- max_hands and reconnect settings ------------------------------------------------

@pytest.mark.parametrize("value", [1, 2, 4, 8])
def test_max_hands_1_to_8(tmp_path, value):
    assert load(tmp_path, with_line("max_hands", value)).max_hands == value


@pytest.mark.parametrize("value", [0, 9, 16, -1])
def test_max_hands_outside_1_to_8_is_an_error(tmp_path, value):
    with pytest.raises(ConfigError, match="'max_hands' must be from 1 to 8"):
        load(tmp_path, with_line("max_hands", value))


def test_reconnect_settings(tmp_path):
    config = load(tmp_path, VALID)
    assert (config.reconnect_initial_ms, config.reconnect_max_ms) == (500, 5000)
    text = with_line("reconnect_initial_ms", 200)
    config = load(tmp_path, text.rstrip("\n") + "\nreconnect_max_ms: 1000\n")
    assert (config.reconnect_initial_ms, config.reconnect_max_ms) == (200, 1000)
    for key, value, message in [("reconnect_initial_ms", 0, "must be 1 or more"),
                                ("reconnect_max_ms", 1.5, "whole number"),
                                ("reconnect_max_ms", 100, "must not be less than")]:
        with pytest.raises(ConfigError, match=message):
            load(tmp_path, with_line(key, value))


def test_the_repository_config_is_valid():
    from pathlib import Path
    config = load_config(Path(__file__).resolve().parent.parent / "config.yaml")
    assert 1 <= config.max_hands <= 8 and config.roi.is_full


# --- backoff ---------------------------------------------------------------------------

def test_backoff_doubles_up_to_the_limit_and_resets():
    b = Backoff(500, 5000)
    assert [b.next() for _ in range(6)] == [0.5, 1.0, 2.0, 4.0, 5.0, 5.0]
    b.reset()
    assert b.next() == 0.5


def test_ffmpeg_low_latency_options_unless_the_user_set_some():
    env = {}
    assert set_ffmpeg_options(env) == FFMPEG_LOW_LATENCY
    assert "rtsp_transport;tcp" in env[FFMPEG_OPTIONS_VAR]
    assert "fflags;nobuffer" in env[FFMPEG_OPTIONS_VAR]
    env = {FFMPEG_OPTIONS_VAR: "rtsp_transport;udp"}
    assert set_ffmpeg_options(env) == "rtsp_transport;udp"


# --- a fake network camera ---------------------------------------------------------------

class FakeStream:
    """Like cv2.VideoCapture on a stream: frames every `period` s, frame n filled with n % 256.
    fail_after: read() fails after this many frames (the network dropped)."""

    def __init__(self, period=0.005, fail_after=None, counter=None, block=0.0):
        self.period, self.fail_after, self.block = period, fail_after, block
        self.counter = counter if counter is not None else [0]
        self.sent = 0
        self.released = False

    def isOpened(self):
        return True

    def read(self):
        if self.block:
            time.sleep(self.block)
        if self.released or (self.fail_after is not None and self.sent >= self.fail_after):
            return False, None
        time.sleep(self.period)
        n = self.counter[0]
        self.counter[0] += 1
        self.sent += 1
        return True, np.full((48, 64, 3), n % 256, np.uint8)

    def release(self):
        self.released = True


class Unreachable:
    def isOpened(self):
        return False

    def release(self):
        pass


class StreamOpener:
    """Replaces cv2.VideoCapture. plan: what each open attempt gives (a FakeStream or
    None = unreachable); after the plan, the last entry repeats."""

    def __init__(self, *plan):
        self.plan = list(plan)
        self.calls = []

    def __call__(self, source, api, params=None):
        self.calls.append((source, api, params, time.monotonic()))
        item = self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]
        return item() if callable(item) else Unreachable()


def stream(opener, **kwargs):
    warnings = []
    src = VideoSource(URL, opener=opener, warn=warnings.append,
                      reconnect_initial_ms=kwargs.pop("initial", 20),
                      reconnect_max_ms=kwargs.pop("longest", 80), **kwargs)
    return src, warnings


def test_stream_opens_with_ffmpeg_and_timeouts(monkeypatch):
    monkeypatch.delenv(FFMPEG_OPTIONS_VAR, raising=False)
    opener = StreamOpener(lambda: FakeStream())
    src, _ = stream(opener)
    with src:
        frame = src.read()
        assert frame.connected and frame.image.shape == (48, 64, 3) and frame.timestamp_ms == 0
        assert src.frame_size == (64, 48) and src.connected is True
    source, api, params, _ = opener.calls[0]
    assert source == URL and api == cv2.CAP_FFMPEG
    assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in params and cv2.CAP_PROP_READ_TIMEOUT_MSEC in params
    import os
    assert os.environ[FFMPEG_OPTIONS_VAR] == FFMPEG_LOW_LATENCY
    assert not src.is_camera and src.kind == "stream"


def test_slow_consumer_gets_only_the_newest_frame():
    counter = [0]
    opener = StreamOpener(lambda: FakeStream(period=0.002, counter=counter))
    src, _ = stream(opener)
    with src:
        indexes = []
        for _ in range(5):
            time.sleep(0.05)                       # a slow pipeline
            frame = src.read()
            produced = counter[0]
            indexes.append(frame.index)
            # the frame is one of the newest: at most 3 behind what was produced
            assert (produced - 1 - int(frame.image[0, 0, 0])) % 256 <= 3
        assert all(b - a > 5 for a, b in zip(indexes, indexes[1:]))   # old frames skipped
        ts = [f.timestamp_ms for f in [src.read() for _ in range(5)]]
        assert ts == sorted(set(ts))


def test_disconnect_publishes_empty_frames_then_reconnects_with_backoff():
    """The stream drops after 5 frames, is unreachable 3 times, then comes back."""
    opener = StreamOpener(lambda: FakeStream(fail_after=5), None, None, None,
                          lambda: FakeStream())
    src, warnings = stream(opener, initial=20, longest=50)
    with src:
        frames = []
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            frames.append(src.read())
            if len(frames) > 8 and frames[-1].connected and any(not f.connected for f in frames):
                break
    kinds = [f.connected for f in frames]
    first_down = kinds.index(False)
    assert all(kinds[:first_down]) and first_down >= 1
    assert not any(kinds[first_down:first_down + 2])                # empty frames meanwhile
    assert kinds[-1] is True                                        # and back
    down = [f for f in frames if not f.connected]
    assert all(f.image is None for f in down)
    ts = [f.timestamp_ms for f in frames]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)             # always increasing
    # waits before the attempts: 20 ms, doubled, capped at 50 ms
    assert src.retry_waits[:4] == [0.02, 0.04, 0.05, 0.05]
    # the attempts really were spaced like that
    times = [c[3] for c in opener.calls[:5]]
    gaps = [b - a for a, b in zip(times[1:], times[2:])]
    assert gaps[0] >= 0.035 and gaps[1] >= 0.045
    # the state change was logged once each way, not every frame
    assert sum("disconnected" in w for w in warnings) == 1
    assert sum("reconnected" in w for w in warnings) == 1


def test_backoff_resets_after_a_good_connection():
    opener = StreamOpener(lambda: FakeStream(fail_after=3), None, lambda: FakeStream(fail_after=3),
                          None)
    src, _ = stream(opener, initial=10, longest=1000)
    with src:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and len(src.retry_waits) < 5:
            src.read()
    # 10 ms after the first drop, 20 ms (unreachable), connected again -> 10 ms again
    assert src.retry_waits[:3] == [0.01, 0.02, 0.01]


def test_empty_frames_come_about_every_100_ms_while_down():
    opener = StreamOpener(None)                        # never reachable
    src, warnings = stream(opener)
    with src:
        start = time.monotonic()
        frames = [src.read() for _ in range(6)]
        elapsed = time.monotonic() - start
    assert all(not f.connected and f.image is None for f in frames)
    assert 0.4 <= elapsed <= 1.5                       # ~10 per second, not a busy loop
    assert [f.timestamp_ms for f in frames] == sorted({f.timestamp_ms for f in frames})
    assert sum("cannot be reached" in w for w in warnings) == 1
    assert any("not reachable yet" in w for w in warnings)


def test_pipeline_publishes_empty_frames_while_the_stream_is_down():
    class Source:
        def __init__(self):
            self.frames = [Frame(np.zeros((90, 160, 3), np.uint8), 0, 0),
                           Frame(None, 100, 0, connected=False),
                           Frame(None, 200, 0, connected=False),
                           Frame(np.zeros((90, 160, 3), np.uint8), 300, 1)]

        def read(self):
            return self.frames.pop(0) if self.frames else None

    class Detector:
        def __init__(self):
            self.calls = []

        def detect(self, image, ts):
            self.calls.append(ts)
            return [Hand(np.tile([0.5, 0.5, 0.0], (21, 1)).astype(np.float32), "Right", 0.9)]

    class Publisher:
        client_count = 0

        def __init__(self):
            self.frames = []

        def publish_frame(self, ts, hands):
            self.frames.append((ts, len(hands)))

        def publish_event(self, *a):
            pass

    class Passthrough:
        def update(self, ts, tracked):
            return tracked

    class NoActions:
        def update(self, ts, hands):
            return []

    detector, publisher = Detector(), Publisher()
    pipeline = Pipeline(Source(), detector, HandTracker(), Passthrough(), NoActions(), publisher)
    results = []
    while (r := pipeline.step()) is not None:
        results.append(r)
    assert detector.calls == [0, 300]                  # no detection without an image
    assert publisher.frames == [(0, 1), (100, 0), (200, 0), (300, 1)]
    assert [r.connected for r in results] == [True, False, False, True]
    assert results[-1].tracked[0].id == 1             # hand kept its id (gap < 300 ms)
    assert pipeline.frames == 2
    stats = Stats(0)
    for r in results:
        stats._results.append(r)
    text = stats.summary(1.0)
    assert "2 frames" in text and "+2 empty frames while the stream was down" in text


# --- clean shutdown ------------------------------------------------------------------------

def test_close_ends_the_reader_thread_quickly():
    opener = StreamOpener(lambda: FakeStream(period=0.01))
    src, _ = stream(opener)
    src.open()
    src.read()
    start = time.monotonic()
    src.close()
    assert time.monotonic() - start < 1.0
    assert not any(t.name == "stream" and t.is_alive() for t in threading.enumerate())
    with pytest.raises(CaptureError):
        src.read()


def test_close_while_retrying_does_not_wait_for_the_backoff():
    opener = StreamOpener(None)
    src, _ = stream(opener, initial=5000, longest=5000)
    src.open()
    start = time.monotonic()
    src.close()
    assert time.monotonic() - start < 1.0
    assert not any(t.name == "stream" and t.is_alive() for t in threading.enumerate())


def test_close_does_not_hang_on_a_blocked_read():
    """A read stuck in the network (up to the read timeout) must not hang close()."""
    opener = StreamOpener(lambda: FakeStream(block=0.3))
    src, warnings = stream(opener, stream_timeout_ms=200)
    src.open()
    start = time.monotonic()
    src.close()
    assert time.monotonic() - start < 2.0
    deadline = time.monotonic() + 2
    while any(t.name == "stream" and t.is_alive() for t in threading.enumerate()):
        assert time.monotonic() < deadline, "reader thread did not end"
        time.sleep(0.05)


def test_read_wakes_up_when_closed_from_another_thread():
    """Ctrl+C ends main's loop; close() then must release a read() that is waiting."""
    opener = StreamOpener(None)
    src, _ = stream(opener)
    src.open()
    errors = []

    def reader():
        try:
            while True:
                src.read()
        except CaptureError as e:
            errors.append(e)

    t = threading.Thread(target=reader)
    t.start()
    time.sleep(0.2)
    src.close()
    t.join(2)
    assert not t.is_alive() and errors


# --- 8 hands ------------------------------------------------------------------------------

def hand_at(x, y):
    return Hand(np.tile([x, y, 0.0], (21, 1)).astype(np.float32), "Right", 0.9)


def eight_positions(t):
    """8 hands around a table (2 per side), each moving in its own small circle."""
    centres = [(0.3, 0.15), (0.7, 0.15), (0.85, 0.35), (0.85, 0.65),
               (0.7, 0.85), (0.3, 0.85), (0.15, 0.65), (0.15, 0.35)]
    return [(cx + 0.04 * np.cos(t * 3 + i), cy + 0.04 * np.sin(t * 3 + i))
            for i, (cx, cy) in enumerate(centres)]


def test_tracker_keeps_8_ids_stable_while_hands_move_and_order_shuffles():
    tracker = HandTracker()
    rng = np.random.default_rng(0)
    first = None
    for n in range(150):                       # 5 s at 30 FPS
        points = eight_positions(n / 30)
        order = rng.permutation(8)             # MediaPipe's order changes every frame
        tracked = tracker.update([hand_at(*points[i]) for i in order], n * 33)
        ids = {int(order[k]): t.id for k, t in enumerate(tracked)}
        if first is None:
            first = ids
            assert sorted(ids.values()) == list(range(1, 9))
        assert ids == first


def test_8_hands_coming_and_going_never_reuse_an_id():
    tracker = HandTracker()
    seen_ids, ts = [], 0
    for round_ in range(4):
        for n in range(10):
            pts = eight_positions(n / 30)
            tracked = tracker.update([hand_at(*p) for p in pts], ts)
            ts += 33
        seen_ids.append(sorted(t.id for t in tracked))
        ts += 500                              # everyone gone longer than 300 ms
        tracker.update([], ts)
    assert seen_ids == [list(range(1 + 8 * r, 9 + 8 * r)) for r in range(4)]


def test_assignment_stays_fast_with_8_hands_and_many_recent_tracks():
    rng = np.random.default_rng(3)
    costs = [[float(c) for c in row] for row in rng.uniform(0, 0.2, (16, 8))]
    start = time.perf_counter()
    for _ in range(20):
        best_assignment(costs, 0.4)
    assert (time.perf_counter() - start) / 20 < 0.02          # was ~0.5 s per frame before


def test_pipeline_with_8_hands_counts_them_and_times_every_stage():
    class Source:
        def __init__(self):
            self.n = 0

        def read(self):
            if self.n >= 60:
                return None
            self.n += 1
            return Frame(np.zeros((90, 160, 3), np.uint8), (self.n - 1) * 33, self.n - 1)

    class Detector:
        def detect(self, image, ts):
            return [hand_at(*p) for p in eight_positions(ts / 1000)]

    from actions import ActionDetector
    from smoothing import HandSmoother
    pipeline = Pipeline(Source(), Detector(), HandTracker(), HandSmoother(), ActionDetector(),
                        None)
    stats = Stats(0)
    ids = set()
    while (r := pipeline.step()) is not None:
        assert len(r.hands) == 8 and set(r.stage_ms) >= {"detect", "track", "smooth", "map",
                                                          "actions", "publish"}
        ids |= {h.id for h in r.hands}
        stats._results.append(r)
    assert ids == set(range(1, 9))
    text = stats.summary(2.0)
    assert "60 frames" in text and "most 8" in text and "average 8.0" in text
