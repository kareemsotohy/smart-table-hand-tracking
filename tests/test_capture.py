"""Capture tests. No camera needed: a small generated video and a fake camera."""

import time

import cv2
import numpy as np
import pytest

import capture
from capture import CaptureError, VideoSource
from config import load_config

# --- generated video -----------------------------------------------------

N_FRAMES = 30
VIDEO_FPS = 10
W, H = 64, 48


def brightness_to_index(image):
    """Frame i is filled with gray level i*8 (white square top left excluded)."""
    return round(float(image[H // 2:, W // 2:].mean()) / 8)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), VIDEO_FPS, (W, H))
    assert writer.isOpened(), "OpenCV cannot write MJPG .avi files here"
    for i in range(N_FRAMES):
        img = np.full((H, W, 3), i * 8, np.uint8)
        img[:16, :16] = 255          # marker at top left: detects mirroring
        writer.write(img)
    writer.release()
    return path


class FakeClock:
    """Time only moves when the test or the code under test says so."""

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def read_all(source):
    frames = []
    while (f := source.read()) is not None:
        frames.append(f)
    return frames


def assert_strictly_increasing(values):
    assert all(b > a for a, b in zip(values, values[1:])), values


# --- video: every_frame ----------------------------------------------------

def test_every_frame_returns_all_frames_in_order(video):
    with VideoSource(str(video), video_mode="every_frame") as src:
        assert src.video_fps == VIDEO_FPS
        assert src.frame_size == (W, H)
        frames = read_all(src)
    assert [f.index for f in frames] == list(range(N_FRAMES))
    assert [brightness_to_index(f.image) for f in frames] == list(range(N_FRAMES))
    # timestamps come from the file's FPS: 10 FPS -> 100 ms apart
    assert [f.timestamp_ms for f in frames] == [i * 100 for i in range(N_FRAMES)]


def test_end_of_video_returns_none_and_stays_none(video):
    with VideoSource(str(video), video_mode="every_frame") as src:
        read_all(src)
        assert src.read() is None
        assert src.read() is None


def test_image_is_not_mirrored(video):
    with VideoSource(str(video), video_mode="every_frame") as src:
        image = src.read().image
    assert image[:16, :16].mean() > 200        # marker still at top left
    assert image[:16, -16:].mean() < 50        # not at top right


# --- video: realtime -------------------------------------------------------

def test_realtime_waits_when_reader_is_fast(video):
    clock = FakeClock()
    with VideoSource(str(video), clock=clock, sleep=clock.sleep) as src:
        frames = read_all(src)
    assert [f.index for f in frames] == list(range(N_FRAMES))
    assert [f.timestamp_ms for f in frames] == [i * 100 for i in range(N_FRAMES)]
    assert clock.slept and all(s == pytest.approx(0.1) for s in clock.slept)


def test_realtime_skips_late_frames_when_reader_is_slow(video):
    clock = FakeClock()
    frames = []
    with VideoSource(str(video), clock=clock, sleep=clock.sleep) as src:
        while (f := src.read()) is not None:
            frames.append(f)
            clock.now += 0.25            # pipeline takes 2.5 video frames per image
    indexes = [f.index for f in frames]
    assert indexes[:5] == [0, 2, 5, 7, 10]
    assert_strictly_increasing(indexes)
    assert len(frames) < N_FRAMES
    # the image really is the frame the index says (skipping worked)
    assert [brightness_to_index(f.image) for f in frames] == indexes
    assert [f.timestamp_ms for f in frames] == [i * 100 for i in indexes]


# --- video: errors and config ---------------------------------------------

def test_missing_video_file(tmp_path):
    with pytest.raises(CaptureError, match="Video file not found"):
        VideoSource(str(tmp_path / "missing.mp4")).open()


def test_unreadable_video_file(tmp_path):
    bad = tmp_path / "broken.avi"
    bad.write_bytes(b"this is not a video")
    with pytest.raises(CaptureError, match="could not be opened"):
        VideoSource(str(bad)).open()


def test_invalid_video_mode():
    with pytest.raises(ValueError):
        VideoSource("x.avi", video_mode="fast")


def test_read_before_open(video):
    with pytest.raises(CaptureError, match="not open"):
        VideoSource(str(video)).read()


def test_switch_to_video_through_config(tmp_path, video):
    (tmp_path / "config.yaml").write_text(
        "source: clip.avi\nmax_hands: 4\nwidth: 1280\nheight: 720\nfps: 30\n"
        "hold_seconds: 1.0\nhold_radius: 0.03\nport: 8765\n"
        "model_path: models/hand_landmarker.task\nvideo_mode: every_frame\n",
        encoding="utf-8")
    config = load_config(tmp_path / "config.yaml")
    with VideoSource.from_config(config) as src:
        assert not src.is_camera
        assert len(read_all(src)) == N_FRAMES


# --- fake camera ------------------------------------------------------------

class FakeCamera:
    """Behaves like cv2.VideoCapture for a webcam. Frame n is filled with n % 256."""

    def __init__(self, size=(W, H), fps=200, unplug_after=None):
        self.size = size
        self.period = 1 / fps
        self.unplug_after = unplug_after
        self.sent = 0
        self.released = False
        self.settings = {}

    def isOpened(self):
        return not self.released

    def set(self, prop, value):
        self.settings[prop] = value
        return True

    def get(self, prop):
        return self.settings.get(prop, 0)

    def read(self):
        if self.released or (self.unplug_after is not None and self.sent >= self.unplug_after):
            time.sleep(0.005)
            return False, None
        time.sleep(self.period)
        image = np.full((self.size[1], self.size[0], 3), self.sent % 256, np.uint8)
        self.sent += 1
        return True, image

    def release(self):
        self.released = True


class NoCamera:
    def isOpened(self):
        return False

    def release(self):
        pass


class Opener:
    """Replaces cv2.VideoCapture: hands out the given captures in order, then NoCamera."""

    def __init__(self, *captures):
        self.queue = list(captures)
        self.calls = []

    def __call__(self, source, api):
        self.calls.append((source, api))
        return self.queue.pop(0) if self.queue else NoCamera()


@pytest.fixture(autouse=True)
def fast_retry(monkeypatch):
    monkeypatch.setattr(capture, "RETRY_INTERVAL", 0.02)


def camera(opener, **kwargs):
    warnings = []
    src = VideoSource(0, opener=opener, warn=warnings.append, **kwargs)
    return src, warnings


def test_camera_tries_directshow_first():
    opener = Opener(FakeCamera())
    src, _ = camera(opener)
    with src:
        assert src.backend == "DirectShow"
    assert opener.calls == [(0, cv2.CAP_DSHOW)]


def test_camera_falls_back_to_default_backend():
    opener = Opener(NoCamera(), FakeCamera())
    src, _ = camera(opener)
    with src:
        assert src.backend == "default"
        assert src.read() is not None
    assert opener.calls == [(0, cv2.CAP_DSHOW), (0, cv2.CAP_ANY)]


def test_missing_camera():
    opener = Opener()
    with pytest.raises(CaptureError, match="Camera 7 could not be opened"):
        VideoSource(7, opener=opener).open()
    assert opener.calls == [(7, cv2.CAP_DSHOW), (7, cv2.CAP_ANY)]


def test_camera_timestamps_start_at_zero_and_increase():
    src, _ = camera(Opener(FakeCamera()))
    with src:
        frames = [src.read() for _ in range(20)]
    assert frames[0].timestamp_ms == 0 and frames[0].index == 0
    assert_strictly_increasing([f.timestamp_ms for f in frames])
    assert_strictly_increasing([f.index for f in frames])


def test_camera_never_returns_the_same_frame_twice():
    # The reader is much faster than the camera: read() must wait for new images.
    src, _ = camera(Opener(FakeCamera(fps=50)))
    with src:
        frames = [src.read() for _ in range(10)]
    assert_strictly_increasing([f.index for f in frames])
    values = [int(f.image[0, 0, 0]) for f in frames]
    assert len(set(values)) == len(values)


def test_camera_slow_reader_gets_latest_frame_only():
    src, _ = camera(Opener(FakeCamera(fps=200)))
    with src:
        frames = []
        for _ in range(5):
            frames.append(src.read())
            time.sleep(0.05)             # pipeline slower than the camera
    gaps = [b.index - a.index for a, b in zip(frames, frames[1:])]
    assert min(gaps) > 1                 # old frames were dropped, not queued


def test_camera_requests_settings_and_warns_once_on_other_resolution():
    cam = FakeCamera(size=(640, 480))
    src, warnings = camera(Opener(cam), width=1280, height=720, fps=30)
    with src:
        for _ in range(10):
            src.read()
        assert src.frame_size == (640, 480)
    assert cam.settings == {cv2.CAP_PROP_FRAME_WIDTH: 1280, cv2.CAP_PROP_FRAME_HEIGHT: 720,
                            cv2.CAP_PROP_FPS: 30}
    assert len(warnings) == 1
    assert "1280x720" in warnings[0] and "640x480" in warnings[0]


def test_camera_no_warning_when_resolution_matches():
    src, warnings = camera(Opener(FakeCamera(size=(W, H))), width=W, height=H)
    with src:
        src.read()
    assert warnings == []


def test_camera_disconnect_then_reconnect():
    first = FakeCamera(unplug_after=5)
    second = FakeCamera()
    # after the unplug: one failed attempt (both backends), then the camera is back
    opener = Opener(first, NoCamera(), NoCamera(), second)
    src, warnings = camera(opener, reconnect_seconds=2)
    with src:
        frames = [src.read() for _ in range(15)]
    assert second.sent > 0
    assert first.released and second.released
    assert_strictly_increasing([f.index for f in frames])
    assert_strictly_increasing([f.timestamp_ms for f in frames])
    assert any("lost" in w for w in warnings)
    assert any("reconnected" in w for w in warnings)


def test_camera_disconnect_gives_up_after_reconnect_seconds():
    cam = FakeCamera(unplug_after=3)
    src, _ = camera(Opener(cam), reconnect_seconds=0.3)
    start = time.monotonic()
    with pytest.raises(CaptureError, match="did not come back within 0.3 s"):
        with src:
            while True:
                src.read()
    assert time.monotonic() - start >= 0.3
    assert src._thread is None and cam.released


@pytest.mark.parametrize("exc", [RuntimeError, KeyboardInterrupt])
def test_close_stops_thread_and_releases_after_error(exc):
    cam = FakeCamera()
    src, _ = camera(Opener(cam))
    with pytest.raises(exc):
        with src:
            src.read()
            thread = src._thread
            raise exc()
    assert not thread.is_alive()
    assert cam.released
    src.close()                          # closing twice is fine
    with pytest.raises(CaptureError, match="not open"):
        src.read()
