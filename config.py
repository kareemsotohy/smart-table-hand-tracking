"""Loads config.yaml into a Config dataclass and checks every value."""

import re
from dataclasses import MISSING, dataclass, fields
from pathlib import Path
from typing import NamedTuple

import yaml


VIDEO_MODES = ("realtime", "every_frame")
MAX_HANDS_LIMIT = 8         # 4 children, 2 hands each
MIN_ROI_PIXELS = 100        # a smaller table area leaves too few pixels per hand
_URL = re.compile(r"^(rtsp|rtsps|http|https)://", re.IGNORECASE)


class Roi(NamedTuple):
    """The table area: an axis-aligned rectangle in 0-1 full-frame coordinates."""
    x: float = 0.0
    y: float = 0.0
    w: float = 1.0
    h: float = 1.0

    @property
    def is_full(self):
        return (self.x, self.y, self.w, self.h) == (0.0, 0.0, 1.0, 1.0)

    def pixel_rect(self, frame_width, frame_height):
        """(left, top, width, height) in whole pixels, inside the frame, at least 1 x 1."""
        left = min(int(round(self.x * frame_width)), frame_width - 1)
        top = min(int(round(self.y * frame_height)), frame_height - 1)
        right = min(max(int(round((self.x + self.w) * frame_width)), left + 1), frame_width)
        bottom = min(max(int(round((self.y + self.h) * frame_height)), top + 1), frame_height)
        return left, top, right - left, bottom - top


FULL_FRAME = Roi()


def source_kind(source):
    """'camera' (an int webcam index), 'stream' (rtsp/http/https URL) or 'file'."""
    if isinstance(source, int) and not isinstance(source, bool):
        return "camera"
    if isinstance(source, str) and _URL.match(source.strip()):
        return "stream"
    return "file"


def roi_size_warning(roi, frame_width, frame_height, minimum=MIN_ROI_PIXELS):
    """A warning text if the ROI is smaller than minimum x minimum pixels, else None."""
    _, _, w, h = roi.pixel_rect(frame_width, frame_height)
    if w >= minimum and h >= minimum:
        return None
    return (f"the roi is only {w}x{h} pixels at {frame_width}x{frame_height}; at least "
            f"{minimum}x{minimum} is needed for hands to be found. Make it larger or "
            "raise the camera resolution.")


class ConfigError(ValueError):
    """The config file is missing, unreadable or has invalid values."""


@dataclass(frozen=True)
class Config:
    source: int | str      # webcam index (0, 1, ...), video file path (resolved
                           # against the config file's folder) or rtsp/http(s) URL
    max_hands: int
    width: int             # requested camera width, pixels (cameras only)
    height: int            # requested camera height, pixels (cameras only)
    fps: int               # requested camera frame rate (cameras only)
    hold_seconds: float    # how long a finger must stay still to select
    hold_radius: float     # how far it may move meanwhile, in 0-1 coordinates
    port: int              # WebSocket port
    model_path: Path       # hand_landmarker.task, resolved against the config file's folder
    video_mode: str = "realtime"    # video files: "realtime" or "every_frame"
    reconnect_seconds: float = 3.0  # cameras: how long to retry after a disconnect
    host: str = "127.0.0.1"         # WebSocket address to listen on; "0.0.0.0" also
                                    # accepts games on other computers
    actions_enabled: bool = True    # send hold_start / select / hold_cancel events;
                                    # false: games do their own logic from frames
    hold_start_ms: int = 200        # finger still this long -> hold_start event
    hold_grace_ms: int = 300        # a hold survives the hand missing this long
    smoothing_enabled: bool = True  # One Euro filter on the fingertip; false: raw points
    smoothing_min_cutoff: float = 1.0   # Hz: smoothing when still (lower: steadier)
    smoothing_beta: float = 10.0        # less lag when moving (higher: less lag, more jitter)
    smoothing_d_cutoff: float = 1.0     # Hz: smoothing of the speed estimate
    smoothing_reset_ms: int = 300   # a hand missing longer restarts at its raw position
    preview: bool = True            # show the camera preview window (main.py --no-preview)
    stats_interval_seconds: float = 5.0   # print timing stats this often; 0 = never
    roi: Roi = FULL_FRAME           # table area to detect in (0-1); full frame = no crop
    reconnect_initial_ms: int = 500     # network stream: first retry after a disconnect
    reconnect_max_ms: int = 5000        # network stream: longest wait between retries


# Keys that may be left out of the file, with their default values.
OPTIONAL = {f.name: f.default for f in fields(Config) if f.default is not MISSING}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_name(v):
    return "null" if v is None else type(v).__name__


# Integer keys -> (lowest allowed, highest allowed or None for no limit)
_INT_RULES = {
    "max_hands": (1, MAX_HANDS_LIMIT),
    "width": (1, None),
    "height": (1, None),
    "fps": (1, None),
    "port": (1, 65535),
}


def _check(data):
    """Return a list of problems, one string each. Empty means valid."""
    problems = []
    names = [f.name for f in fields(Config)]

    for key in data:
        if key not in names:
            problems.append(f"unknown key '{key}' (allowed: {', '.join(names)})")
    for key in names:
        if key not in data and key not in OPTIONAL:
            problems.append(f"missing key '{key}'")

    def bad_type(key, expected):
        v = data[key]
        problems.append(f"'{key}' must be {expected}, got {_type_name(v)} ({v!r})")

    if "source" in data:
        v = data["source"]
        if _is_int(v):
            if v < 0:
                problems.append(f"'source' as a webcam index must be 0 or more, got {v}")
        elif isinstance(v, str):
            if not v.strip():
                problems.append("'source' must not be empty")
            elif v.strip().lower().startswith(("rtsp:", "rtsps:", "http:", "https:")) \
                    and source_kind(v) != "stream":
                problems.append(f"'source' looks like a URL but is not one: {v!r} "
                                "(expected e.g. rtsp://192.168.1.20:554/stream)")
        else:
            bad_type("source", "a webcam index (integer), a video file path or an "
                     "rtsp/http(s) URL (text)")

    for key, (low, high) in _INT_RULES.items():
        if key not in data:
            continue
        v = data[key]
        if not _is_int(v):
            bad_type(key, "an integer")
        elif v < low or (high is not None and v > high):
            limit = f"from {low} to {high}" if high is not None else f"{low} or more"
            problems.append(f"'{key}' must be {limit}, got {v}")

    if "hold_seconds" in data:
        v = data["hold_seconds"]
        if not _is_number(v):
            bad_type("hold_seconds", "a number")
        elif not v > 0:
            problems.append(f"'hold_seconds' must be more than 0, got {v}")

    if "hold_radius" in data:
        v = data["hold_radius"]
        if not _is_number(v):
            bad_type("hold_radius", "a number")
        elif not 0 < v <= 1:
            problems.append(f"'hold_radius' must be more than 0 and at most 1, got {v}")

    if "model_path" in data:
        v = data["model_path"]
        if not isinstance(v, str):
            bad_type("model_path", "a file path (text)")
        elif not v.strip():
            problems.append("'model_path' must not be empty")

    if "video_mode" in data:
        v = data["video_mode"]
        if not isinstance(v, str):
            bad_type("video_mode", f"one of {', '.join(VIDEO_MODES)} (text)")
        elif v not in VIDEO_MODES:
            problems.append(f"'video_mode' must be one of {', '.join(VIDEO_MODES)}, got {v!r}")

    if "host" in data:
        v = data["host"]
        if not isinstance(v, str):
            bad_type("host", "an address (text), e.g. 127.0.0.1")
        elif not v.strip():
            problems.append("'host' must not be empty (use 127.0.0.1 for this computer only)")

    if "reconnect_seconds" in data:
        v = data["reconnect_seconds"]
        if not _is_number(v):
            bad_type("reconnect_seconds", "a number")
        elif not v >= 0:
            problems.append(f"'reconnect_seconds' must be 0 or more, got {v}")

    if "actions_enabled" in data and not isinstance(data["actions_enabled"], bool):
        bad_type("actions_enabled", "true or false")

    if "hold_grace_ms" in data:
        v = data["hold_grace_ms"]
        if not _is_int(v):
            bad_type("hold_grace_ms", "a whole number of milliseconds")
        elif v < 0:
            problems.append(f"'hold_grace_ms' must be 0 or more, got {v}")

    if "hold_start_ms" in data:
        v = data["hold_start_ms"]
        if not _is_int(v):
            bad_type("hold_start_ms", "a whole number of milliseconds")
        elif v < 0:
            problems.append(f"'hold_start_ms' must be 0 or more, got {v}")

    if "smoothing_enabled" in data and not isinstance(data["smoothing_enabled"], bool):
        bad_type("smoothing_enabled", "true or false")

    for key in ("smoothing_min_cutoff", "smoothing_d_cutoff"):
        if key in data:
            v = data[key]
            if not _is_number(v):
                bad_type(key, "a number (Hz)")
            elif not 0 < v < float("inf"):
                problems.append(f"'{key}' must be more than 0, got {v}")

    if "smoothing_beta" in data:
        v = data["smoothing_beta"]
        if not _is_number(v):
            bad_type("smoothing_beta", "a number")
        elif not 0 <= v < float("inf"):
            problems.append(f"'smoothing_beta' must be 0 or more, got {v}")

    if "smoothing_reset_ms" in data:
        v = data["smoothing_reset_ms"]
        if not _is_int(v):
            bad_type("smoothing_reset_ms", "a whole number of milliseconds")
        elif v < 0:
            problems.append(f"'smoothing_reset_ms' must be 0 or more, got {v}")

    if "preview" in data and not isinstance(data["preview"], bool):
        bad_type("preview", "true or false")

    if "stats_interval_seconds" in data:
        v = data["stats_interval_seconds"]
        if not _is_number(v):
            bad_type("stats_interval_seconds", "a number of seconds")
        elif not 0 <= v < float("inf"):
            problems.append(f"'stats_interval_seconds' must be 0 (off) or more, got {v}")

    if "roi" in data:
        problems.extend(_check_roi(data["roi"]))

    for key in ("reconnect_initial_ms", "reconnect_max_ms"):
        if key in data:
            v = data[key]
            if not _is_int(v):
                bad_type(key, "a whole number of milliseconds")
            elif v < 1:
                problems.append(f"'{key}' must be 1 or more, got {v}")
    first = data.get("reconnect_initial_ms", OPTIONAL["reconnect_initial_ms"])
    longest = data.get("reconnect_max_ms", OPTIONAL["reconnect_max_ms"])
    if _is_int(first) and _is_int(longest) and first >= 1 and longest >= 1 and longest < first:
        problems.append(f"'reconnect_max_ms' ({longest}) must not be less than "
                        f"'reconnect_initial_ms' ({first})")

    # hold_start must come before select. Uses the default hold_start_ms if the key
    # is left out; compared only when both values are valid on their own.
    start_ms = data.get("hold_start_ms", OPTIONAL["hold_start_ms"])
    hold_seconds = data.get("hold_seconds")
    if (_is_int(start_ms) and start_ms >= 0 and _is_number(hold_seconds)
            and hold_seconds > 0 and not start_ms / 1000 < hold_seconds):
        problems.append(f"'hold_start_ms' ({start_ms} ms) must be less than hold_seconds "
                        f"({hold_seconds} s = {hold_seconds * 1000:g} ms)")

    return problems


_ROI_EPSILON = 1e-9         # 0.7 + 0.3 is 1.0000000000000002 in floating point


def _check_roi(v):
    example = "e.g. roi: {x: 0.1, y: 0.05, w: 0.8, h: 0.9}"
    if not isinstance(v, dict):
        return [f"'roi' must be x, y, w, h (0-1), {example}; got {_type_name(v)} ({v!r})"]
    problems = []
    keys = ("x", "y", "w", "h")
    for k in v:
        if k not in keys:
            problems.append(f"'roi' has an unknown key '{k}' (allowed: x, y, w, h)")
    for k in keys:
        if k not in v:
            problems.append(f"'roi' is missing '{k}' ({example})")
        elif not _is_number(v[k]) or v[k] != v[k] or v[k] in (float("inf"), float("-inf")):
            problems.append(f"'roi.{k}' must be a number, got {_type_name(v[k])} ({v[k]!r})")
    if problems:
        return problems
    x, y, w, h = (float(v[k]) for k in keys)
    if x < 0:
        problems.append(f"'roi.x' must be 0 or more, got {x:g}")
    if y < 0:
        problems.append(f"'roi.y' must be 0 or more, got {y:g}")
    if not w > 0:
        problems.append(f"'roi.w' must be more than 0, got {w:g}")
    if not h > 0:
        problems.append(f"'roi.h' must be more than 0, got {h:g}")
    if x + w > 1 + _ROI_EPSILON:
        problems.append(f"'roi' x + w must be at most 1, got {x:g} + {w:g} = {x + w:g}")
    if y + h > 1 + _ROI_EPSILON:
        problems.append(f"'roi' y + h must be at most 1, got {y:g} + {h:g} = {y + h:g}")
    return problems


def redact_source(source):
    """The source for printing: a password in a URL is replaced by ***."""
    if source_kind(source) != "stream":
        return source
    return re.sub(r"^([a-z]+://[^/@:]*):[^/]*@", r"\1:***@", source.strip(),
                  flags=re.IGNORECASE)


def load_config(path="config.yaml"):
    """Read and validate a YAML config file. Raises ConfigError on any problem.

    A relative model_path or video file source is resolved against the folder
    of the config file, so it works whatever the current directory is.
    Whether those files exist is not checked here. Optional keys that are
    left out get their defaults (see OPTIONAL).
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{path}: file not found") from None
    except OSError as e:
        raise ConfigError(f"{path}: cannot read file ({e.strerror})") from None

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML ({e})") from None

    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected 'key: value' lines, got {_type_name(data)}")

    problems = _check(data)
    if problems:
        raise ConfigError(f"{path}:\n" + "\n".join(f"  - {p}" for p in problems))

    values = {**OPTIONAL, **data}
    for key in ("hold_seconds", "hold_radius", "reconnect_seconds",
                "smoothing_min_cutoff", "smoothing_beta", "smoothing_d_cutoff",
                "stats_interval_seconds"):
        values[key] = float(values[key])
    values["model_path"] = (path.parent / values["model_path"]).resolve()
    if source_kind(values["source"]) == "file":
        values["source"] = str((path.parent / values["source"]).resolve())
    elif source_kind(values["source"]) == "stream":
        values["source"] = values["source"].strip()
    if isinstance(values["roi"], dict):
        r = values["roi"]
        x, y = float(r["x"]), float(r["y"])
        # Clip the floating-point excess (0.7 + 0.3) so the crop stays inside the frame.
        values["roi"] = Roi(x, y, min(float(r["w"]), 1.0 - x), min(float(r["h"]), 1.0 - y))
    return Config(**values)


def check_timing(config, frame_interval_ms, tracker_missing_ms=300):
    """Warnings for times that are too short for the measured frame rate.

    frame_interval_ms: the measured time between two processed frames.
    tracker_missing_ms: how long the tracker keeps a lost hand's id.
    Each of these must be longer than one frame interval, or a single missed
    detection already counts as a lost hand. Returns a list of strings, empty
    when all is well.
    """
    fps = 1000 / frame_interval_ms if frame_interval_ms > 0 else float("inf")
    measured = f"the time between two frames ({frame_interval_ms:.0f} ms at {fps:.1f} FPS)"
    warnings = []
    if config.actions_enabled and config.hold_grace_ms <= frame_interval_ms:
        warnings.append(f"hold_grace_ms ({config.hold_grace_ms} ms) is not longer than "
                        f"{measured}: one missed frame cancels a hold. Raise hold_grace_ms.")
    if config.smoothing_enabled and config.smoothing_reset_ms <= frame_interval_ms:
        warnings.append(f"smoothing_reset_ms ({config.smoothing_reset_ms} ms) is not longer "
                        f"than {measured}: the fingertip is not smoothed between frames. "
                        "Raise smoothing_reset_ms.")
    if tracker_missing_ms <= frame_interval_ms:
        warnings.append(f"the tracker keeps a lost hand for {tracker_missing_ms} ms, not longer "
                        f"than {measured}: hands get a new id after one missed frame.")
    return warnings
