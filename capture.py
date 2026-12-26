"""Gives the pipeline frames from a webcam, a video file or a network camera.

    with VideoSource.from_config(config) as video:
        while (frame := video.read()) is not None:
            frame.image, frame.timestamp_ms, frame.index, frame.connected

Camera: a background thread reads all the time and keeps only the newest
frame, so the pipeline never works on an old image. read() waits for a frame
it has not returned yet.

Network stream (rtsp://, http://, https://): read with OpenCV's FFMPEG backend
in a background thread that keeps only the newest frame, so delay cannot build
up. Low-latency FFmpeg options (TCP, no buffering) are set first. When the
stream drops, it reconnects on its own, waiting reconnect_initial_ms, then
twice as long each time up to reconnect_max_ms. Meanwhile read() returns a
Frame with image None and connected False about every 100 ms, so the pipeline
can publish empty frames. The state change is logged once, not every frame.

Video file, two modes:
  realtime     plays at the file's own speed and skips frames the pipeline
               is too slow for, like a camera would.
  every_frame  returns every frame in order, as fast as the pipeline reads.

Images are returned as OpenCV gives them (BGR), never mirrored.
"""

import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from config import VIDEO_MODES, redact_source, source_kind

FIRST_FRAME_TIMEOUT = 5.0   # seconds to wait for a camera's first frame
RETRY_INTERVAL = 0.25       # seconds between reconnect attempts
DEFAULT_VIDEO_FPS = 30.0    # used when a video file does not say its FPS

# (OpenCV backend, name). DirectShow starts faster on Windows; the default
# backend is the fallback (and the only one that works on other systems).
CAMERA_BACKENDS = ((cv2.CAP_DSHOW, "DirectShow"), (cv2.CAP_ANY, "default"))

# Network streams. FFmpeg reads these from the environment when a capture opens.
FFMPEG_OPTIONS_VAR = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
FFMPEG_LOW_LATENCY = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
STREAM_TIMEOUT_MS = 3000        # opening or reading a stream gives up after this long
DISCONNECTED_INTERVAL = 0.1     # seconds between empty frames while a stream is down


class CaptureError(RuntimeError):
    """The source cannot be opened, or a camera was lost for good."""


@dataclass(frozen=True)
class Frame:
    image: np.ndarray   # BGR, height x width x 3, not mirrored
    timestamp_ms: int   # 0 for the first frame read, then always increasing
    index: int          # position in the source, 0 for the first frame read;
                        # a gap means frames were skipped
    connected: bool = True   # False: a network stream is down; image is None


class Backoff:
    """Waits between reconnect attempts: initial, then twice as long, up to longest."""

    def __init__(self, initial_ms, longest_ms):
        self.initial_ms, self.longest_ms = initial_ms, longest_ms
        self._next_ms = initial_ms

    def next(self):
        """The next wait in seconds."""
        ms = self._next_ms
        self._next_ms = min(self._next_ms * 2, self.longest_ms)
        return ms / 1000

    def reset(self):
        self._next_ms = self.initial_ms


def set_ffmpeg_options(environ=os.environ):
    """Low-latency FFmpeg options for network streams, unless the user set their own.
    Returns the options in use."""
    return environ.setdefault(FFMPEG_OPTIONS_VAR, FFMPEG_LOW_LATENCY)


def _warn(message):
    print(f"Warning: {message}", file=sys.stderr)


class VideoSource:
    """A webcam (source is an int), a video file (a path) or a network stream (a URL)."""

    def __init__(self, source, *, width=None, height=None, fps=None,
                 video_mode="realtime", reconnect_seconds=3.0,
                 reconnect_initial_ms=500, reconnect_max_ms=5000,
                 stream_timeout_ms=STREAM_TIMEOUT_MS,
                 opener=cv2.VideoCapture, clock=time.monotonic, sleep=time.sleep,
                 warn=_warn):
        """width, height, fps: requested camera settings, ignored for files and streams.
        reconnect_seconds: webcam only. reconnect_initial_ms, reconnect_max_ms: streams.
        opener, clock, sleep, warn: replaceable for tests.
        """
        if video_mode not in VIDEO_MODES:
            raise ValueError(f"video_mode must be one of {VIDEO_MODES}, got {video_mode!r}")
        self.source = source
        self.kind = source_kind(source)
        self.is_camera = self.kind == "camera"
        self.is_stream = self.kind == "stream"
        self.width, self.height, self.fps = width, height, fps
        self.video_mode = video_mode
        self.reconnect_seconds = reconnect_seconds
        self.reconnect_initial_ms, self.reconnect_max_ms = reconnect_initial_ms, reconnect_max_ms
        self.stream_timeout_ms = stream_timeout_ms
        self._opener, self._clock, self._sleep, self._warn = opener, clock, sleep, warn
        self.connected = None    # stream: None before the first attempt, then True/False
        self.retry_waits = []    # stream: the waits used before reconnect attempts, seconds

        self.frame_size = None   # (width, height) actually delivered
        self.backend = None      # camera backend name
        self.video_fps = None    # video file FPS
        self._cap = None
        self._is_open = False
        self._ended = False
        self._first = None       # (index, timestamp_ms) of the first frame read
        self._last_index = -1    # last index returned, in source numbering

        # camera thread state
        self._thread = None
        self._stop = threading.Event()
        self._cond = threading.Condition()
        self._latest = None      # newest (raw index, raw ms, image)
        self._error = None

    @classmethod
    def from_config(cls, config, **kwargs):
        return cls(config.source, width=config.width, height=config.height,
                   fps=config.fps, video_mode=config.video_mode,
                   reconnect_seconds=config.reconnect_seconds,
                   reconnect_initial_ms=config.reconnect_initial_ms,
                   reconnect_max_ms=config.reconnect_max_ms, **kwargs)

    @property
    def description(self):
        if self.is_stream:
            state = {None: "connecting", True: "connected", False: "disconnected"}
            return f"network stream {redact_source(self.source)} ({state[self.connected]})"
        if self.is_camera:
            return f"camera {self.source} ({self.backend or 'not open'})"
        fps = f", {self.video_fps:g} FPS" if self.video_fps else ""
        return f"video file {self.source} ({self.video_mode}{fps})"

    # --- open / close ----------------------------------------------------

    def open(self):
        if self._is_open:
            return self
        self._ended, self._first, self._last_index = False, None, -1
        self._latest, self._error = None, None
        if self.is_camera:
            self._open_camera()
        elif self.is_stream:
            self._open_stream()
        else:
            self._open_video()
        self._is_open = True
        return self

    def close(self):
        """Stop the camera thread and release the device. Safe to call twice."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            # A stream reader may be inside cap.read() for up to stream_timeout_ms.
            wait = self.stream_timeout_ms / 1000 + 1.0 if self.is_stream else 2.0
            self._thread.join(timeout=wait)
            if self._thread.is_alive():
                self._warn(f"{self._name()} reader is still waiting for the network; "
                           "it will stop on its own.")
            self._thread = None
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self._is_open = False

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # --- read ------------------------------------------------------------

    def read(self):
        """Return the next Frame, or None at the end of a video file.

        Raises CaptureError if the source is not open or a camera was lost.
        """
        if not self._is_open:
            raise CaptureError("source is not open")
        if self.is_stream:
            return self._read_stream()
        if self.is_camera:
            raw = self._read_camera()
        elif self._ended:
            return None
        elif self.video_mode == "every_frame":
            raw = self._read_video_every_frame()
        else:
            raw = self._read_video_realtime()
        if raw is None:
            self._ended = True
            return None

        index, ms, image = raw
        self._last_index = index
        if self._first is None:
            self._first = (index, ms)
        return Frame(image, ms - self._first[1], index - self._first[0])

    # --- camera ----------------------------------------------------------

    def _open_camera_device(self):
        """Try each backend; return (capture, backend name) or (None, None)."""
        for api, name in CAMERA_BACKENDS:
            cap = self._opener(self.source, api)
            if cap is not None and cap.isOpened():
                if self.width:
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                if self.height:
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                if self.fps:
                    cap.set(cv2.CAP_PROP_FPS, self.fps)
                return cap, name
            if cap is not None:
                cap.release()
        return None, None

    def _open_camera(self):
        cap, backend = self._open_camera_device()
        if cap is None:
            raise CaptureError(
                f"Camera {self.source} could not be opened. Check that it is connected "
                "and not in use by another program (Camera app, Teams, Zoom), "
                "or set 'source' in config.yaml to another index or a video file.")
        self._cap, self.backend = cap, backend
        self._stop.clear()
        self._thread = threading.Thread(target=self._camera_loop, name="camera", daemon=True)
        self._thread.start()

        with self._cond:
            self._cond.wait_for(lambda: self._latest is not None or self._error is not None,
                                timeout=FIRST_FRAME_TIMEOUT + self.reconnect_seconds)
            latest, error = self._latest, self._error
        if latest is None:
            self.close()
            raise error or CaptureError(
                f"Camera {self.source} opened but sent no image within "
                f"{FIRST_FRAME_TIMEOUT + self.reconnect_seconds:g} s.")

        h, w = latest[2].shape[:2]
        self.frame_size = (w, h)
        if self.width and self.height and (w, h) != (self.width, self.height):
            self._warn(f"camera {self.source} does not support {self.width}x{self.height}; "
                       f"using {w}x{h}.")

    def _camera_loop(self):
        """Background thread: read frames, keep only the newest, reconnect if lost."""
        cap = self._cap
        index = -1
        last_ms = -1
        start = None
        lost_since = None
        while not self._stop.is_set():
            ok, image = cap.read() if cap is not None else (False, None)
            if self._stop.is_set():
                break
            if ok and image is not None:
                now = self._clock()
                if lost_since is not None:
                    self._warn(f"camera {self.source} reconnected.")
                    lost_since = None
                if start is None:
                    start = now
                index += 1
                last_ms = max(int((now - start) * 1000), last_ms + 1)
                with self._cond:
                    self._latest = (index, last_ms, image)
                    self._cond.notify_all()
                continue

            # No image: the camera was unplugged or stopped. Retry until the deadline.
            now = self._clock()
            if lost_since is None:
                lost_since = now
                self._warn(f"camera {self.source} lost, trying to reconnect for "
                           f"{self.reconnect_seconds:g} s.")
            if now - lost_since >= self.reconnect_seconds:
                with self._cond:
                    self._error = CaptureError(
                        f"Camera {self.source} stopped sending images and did not come "
                        f"back within {self.reconnect_seconds:g} s.")
                    self._cond.notify_all()
                return
            if cap is not None:
                cap.release()
                cap = None
            if self._stop.wait(RETRY_INTERVAL):
                break
            cap, backend = self._open_camera_device()
            if cap is not None:
                self.backend = backend
            self._cap = cap

    def _read_camera(self):
        """Wait for a frame newer than the last one returned."""
        timeout = FIRST_FRAME_TIMEOUT + self.reconnect_seconds
        with self._cond:
            got = self._cond.wait_for(
                lambda: self._error is not None or self._stop.is_set()
                or (self._latest is not None and self._latest[0] > self._last_index),
                timeout=timeout)
            if self._error is not None:
                raise self._error
            if self._stop.is_set():
                raise CaptureError("source was closed")
            if not got:
                raise CaptureError(f"Camera {self.source} sent no new image for {timeout:g} s.")
            return self._latest

    # --- network stream --------------------------------------------------

    def _name(self):
        return f"stream {redact_source(self.source)}" if self.is_stream else str(self.source)

    def _open_stream(self):
        options = set_ffmpeg_options()
        if options != FFMPEG_LOW_LATENCY:
            self._warn(f"using your own {FFMPEG_OPTIONS_VAR}={options!r}.")
        self._stream_start = self._clock()
        self._last_stream_ms = -1
        self._stop.clear()
        self._thread = threading.Thread(target=self._stream_loop, name="stream", daemon=True)
        self._thread.start()
        with self._cond:
            self._cond.wait_for(lambda: self._latest is not None or self.connected is False,
                                timeout=FIRST_FRAME_TIMEOUT)
        if self._latest is None:
            self._warn(f"{self._name()} is not reachable yet; retrying in the background. "
                       "Empty frames are sent until it connects.")

    def _open_stream_device(self):
        t = int(self.stream_timeout_ms)
        try:
            cap = self._opener(self.source, cv2.CAP_FFMPEG,
                               [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, t, cv2.CAP_PROP_READ_TIMEOUT_MSEC, t])
        except Exception:                           # e.g. cv2.error on a bad URL
            return None
        if cap is not None and cap.isOpened():
            return cap
        if cap is not None:
            cap.release()
        return None

    def _set_connected(self, connected):
        """Log a change of state once, and wake up read()."""
        if connected == self.connected:
            return
        before, self.connected = self.connected, connected
        if connected and before is False:
            self._warn(f"{self._name()} reconnected.")
        elif not connected and before is None:
            self._warn(f"{self._name()} cannot be reached; retrying every "
                       f"{self.reconnect_initial_ms / 1000:g}-{self.reconnect_max_ms / 1000:g} s.")
        elif not connected:
            self._warn(f"{self._name()} disconnected; reconnecting every "
                       f"{self.reconnect_initial_ms / 1000:g}-{self.reconnect_max_ms / 1000:g} s. "
                       "Empty frames are sent meanwhile.")
        with self._cond:
            self._cond.notify_all()

    def _stream_loop(self):
        """Background thread: connect, read and keep only the newest frame, reconnect
        with backoff. It owns the capture object and releases it itself."""
        backoff = Backoff(self.reconnect_initial_ms, self.reconnect_max_ms)
        index = -1
        while not self._stop.is_set():
            cap = self._open_stream_device()
            if cap is not None:
                while not self._stop.is_set():
                    ok, image = cap.read()
                    if self._stop.is_set() or not ok or image is None:
                        break
                    now = self._clock()
                    index += 1
                    backoff.reset()
                    with self._cond:
                        if self.frame_size is None:
                            self.frame_size = (image.shape[1], image.shape[0])
                        self._latest = (index, now, image)
                        self._cond.notify_all()
                    self._set_connected(True)
                cap.release()
            if self._stop.is_set():
                break
            self._set_connected(False)
            wait = backoff.next()
            self.retry_waits.append(wait)
            del self.retry_waits[:-100]
            if self._stop.wait(wait):
                break

    def _stream_ms(self, clock_time):
        """ms since open on one clock for frames and empty frames, always increasing."""
        ms = max(int((clock_time - self._stream_start) * 1000), self._last_stream_ms + 1)
        self._last_stream_ms = ms
        return ms

    def _read_stream(self):
        """The newest frame not returned yet; while down, an empty frame every 100 ms."""
        def frame(index, ms, image, connected=True):
            if self._first is None:
                self._first = (max(index, 0), ms)
            return Frame(image, ms - self._first[1], max(index - self._first[0], 0), connected)

        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda: self._stop.is_set() or self.connected is False
                    or (self._latest is not None and self._latest[0] > self._last_index),
                    timeout=DISCONNECTED_INTERVAL)
                if self._stop.is_set():
                    raise CaptureError("source was closed")
                latest = self._latest
            if latest is not None and latest[0] > self._last_index:
                index, at, image = latest
                self._last_index = index
                return frame(index, self._stream_ms(at), image)
            if self.connected is not True:
                # down (or not connected yet): an empty frame, at most every 100 ms
                if getattr(self, "_last_empty", None) is not None:
                    left = self._last_empty + DISCONNECTED_INTERVAL - self._clock()
                    if left > 0:
                        self._stop.wait(left)
                self._last_empty = self._clock()
                return frame(self._last_index, self._stream_ms(self._last_empty), None, False)

    # --- video file ------------------------------------------------------

    def _open_video(self):
        path = Path(self.source)
        if not path.is_file():
            raise CaptureError(f"Video file not found: {path}")
        cap = self._opener(str(path), cv2.CAP_ANY)
        if cap is None or not cap.isOpened():
            if cap is not None:
                cap.release()
            raise CaptureError(f"Video file could not be opened (damaged or unsupported "
                               f"format): {path}")
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not (isinstance(fps, (int, float)) and math.isfinite(fps) and fps > 0):
            self._warn(f"{path} does not say its FPS; assuming {DEFAULT_VIDEO_FPS:g}.")
            fps = DEFAULT_VIDEO_FPS
        self._cap = cap
        self.video_fps = float(fps)
        self.frame_size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                           int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        self._next_index = 0    # index of the frame cap.read() returns next
        self._last_video_ms = -1
        self._start = None      # clock time of the first read, realtime mode

    def _video_ms(self, index):
        """Timestamp from the video's FPS, kept strictly increasing even above 1000 FPS."""
        ms = max(round(index * 1000 / self.video_fps), self._last_video_ms + 1)
        self._last_video_ms = ms
        return ms

    def _read_video_every_frame(self):
        ok, image = self._cap.read()
        if not ok:
            return None
        index = self._next_index
        self._next_index += 1
        return index, self._video_ms(index), image

    def _read_video_realtime(self):
        now = self._clock()
        if self._start is None:
            self._start = now
        # The frame that should be on screen now, but never one already returned.
        target = max(int((now - self._start) * self.video_fps), self._last_index + 1)
        wait = self._start + target / self.video_fps - now
        if wait > 0:
            self._sleep(wait)   # faster than the video: wait like a camera would
        while self._next_index < target:   # slower than the video: skip late frames
            if not self._cap.grab():
                return None
            self._next_index += 1
        ok, image = self._cap.read()
        if not ok:
            return None
        self._next_index += 1
        return target, self._video_ms(target), image
