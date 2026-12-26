"""Evaluation of recorded videos: labels, metrics and the report (scripts/evaluate.py).

    labels = load_labels("recordings/s1_one_hand.labels.yaml")
    run = run_video("recordings/s1_one_hand.mp4", config, labels=labels)
    metrics = video_metrics(run)
    write_report(out_dir, [run], [metrics], settings)

Ground truth is coarse on purpose (recordings/README.md): time segments with
the number of hands that should be visible, and a list of expected events.
Frames are compared with the segment they fall in; `margin_s` at each end of
a segment is left out, because a person labelling a video cannot say to the
frame when a hand came in.

The real pipeline components run on the video (pipeline.py), with the
publisher replaced by an in-memory collector. Only processing time is
measured: the camera, network and display delays come on top
(docs/test-protocol.md, "Measuring the end-to-end delay").
"""

import ctypes
import datetime
import json
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SIDES = ("top", "right", "bottom", "left")
LABELLED_EVENTS = ("select", "grab", "release")
SCENARIOS = tuple(f"S{n}" for n in range(1, 10))
PINCH_AVAILABLE = False         # no pinch detection (grab/release) in v1.0.0
EVENT_WINDOW_S = 0.5            # an expected event matches the same event within +-500 ms
DEFAULT_MARGIN_S = 0.25         # left out at each end of a segment
MIN_JITTER_FRAMES = 10          # a hand needs this many frames in a still segment
STAGES = ("capture", "detect", "track", "smooth", "map", "actions", "publish")
VIDEO_SUFFIXES = (".mp4", ".avi", ".mov", ".mkv", ".m4v")

TARGET_FPS = 20.0
TARGET_DELAY_MS = 150.0
TARGET_DETECTION = 0.95


# --- labels -------------------------------------------------------------------------------

class LabelsError(ValueError):
    """A labels file is missing, unreadable or invalid."""


@dataclass(frozen=True)
class Segment:
    start_s: float
    end_s: float
    expected_hands: int
    side: str | None = None
    still: bool = False
    note: str = ""

    @property
    def label(self):
        extra = [f"{self.expected_hands} hand{'s' if self.expected_hands != 1 else ''}"]
        if self.side:
            extra.append(f"from {self.side}")
        if self.still:
            extra.append("still")
        if self.note:
            extra.append(self.note)
        return f"{self.start_s:g}-{self.end_s:g} s ({', '.join(extra)})"


@dataclass(frozen=True)
class ExpectedEvent:
    time_s: float
    name: str
    hand: str | None = None


@dataclass(frozen=True)
class Labels:
    segments: tuple
    events: tuple | None      # None: events not labelled (no matching, no "extra")
    scenario: str | None = None
    notes: str = ""
    path: str = ""


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_labels(data, path=""):
    """Check a parsed labels document. Raises LabelsError listing every problem."""
    problems = []
    if not isinstance(data, dict):
        raise LabelsError(f"{path}: expected 'segments:' and 'events:', got "
                          f"{type(data).__name__}")
    allowed = {"segments", "events", "scenario", "notes", "video"}
    for key in data:
        if key not in allowed:
            problems.append(f"unknown key '{key}' (allowed: {', '.join(sorted(allowed))})")
    scenario = data.get("scenario")
    if scenario is not None and scenario not in SCENARIOS:
        problems.append(f"'scenario' must be one of S1-S9, got {scenario!r}")
    notes = data.get("notes", "")
    if not isinstance(notes, str):
        problems.append("'notes' must be text")

    segments = []
    raw_segments = data.get("segments")
    if raw_segments is None:
        problems.append("missing 'segments' (a list; may be empty: segments: [])")
        raw_segments = []
    elif not isinstance(raw_segments, list):
        problems.append("'segments' must be a list")
        raw_segments = []
    seg_keys = {"start_s", "end_s", "expected_hands", "side", "still", "note"}
    for i, s in enumerate(raw_segments, 1):
        where = f"segment {i}"
        if not isinstance(s, dict):
            problems.append(f"{where}: must be start_s, end_s, expected_hands, ...")
            continue
        bad = False
        for key in s:
            if key not in seg_keys:
                problems.append(f"{where}: unknown key '{key}' (allowed: {', '.join(sorted(seg_keys))})")
                bad = True
        for key in ("start_s", "end_s"):
            if key not in s:
                problems.append(f"{where}: missing '{key}'")
                bad = True
            elif not _num(s[key]) or s[key] < 0:
                problems.append(f"{where}: '{key}' must be a number of seconds, 0 or more, "
                                f"got {s[key]!r}")
                bad = True
        n = s.get("expected_hands")
        if n is None:
            problems.append(f"{where}: missing 'expected_hands'")
            bad = True
        elif not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 8:
            problems.append(f"{where}: 'expected_hands' must be a whole number 0-8, got {n!r}")
            bad = True
        side = s.get("side")
        if side is not None and side not in SIDES:
            problems.append(f"{where}: 'side' must be one of {', '.join(SIDES)}, got {side!r}")
            bad = True
        still = s.get("still", False)
        if not isinstance(still, bool):
            problems.append(f"{where}: 'still' must be true or false, got {still!r}")
            bad = True
        note = s.get("note", "")
        if not isinstance(note, str):
            note = str(note)
        if not bad and not s["end_s"] > s["start_s"]:
            problems.append(f"{where}: end_s ({s['end_s']}) must be after start_s ({s['start_s']})")
            bad = True
        if not bad:
            segments.append(Segment(float(s["start_s"]), float(s["end_s"]), n, side, still, note))
    ordered = sorted(segments, key=lambda s: s.start_s)
    for a, b in zip(ordered, ordered[1:]):
        if b.start_s < a.end_s - 1e-9:
            problems.append(f"segments {a.start_s:g}-{a.end_s:g} s and {b.start_s:g}-{b.end_s:g} s "
                            "overlap")

    events = None
    if "events" in data:
        events = []
        raw_events = data["events"] if data["events"] is not None else []
        if not isinstance(raw_events, list):
            problems.append("'events' must be a list (may be empty: events: [])")
            raw_events = []
        for i, e in enumerate(raw_events, 1):
            where = f"event {i}"
            if not isinstance(e, dict):
                problems.append(f"{where}: must be time_s, name and optional hand")
                continue
            for key in e:
                if key not in ("time_s", "name", "hand"):
                    problems.append(f"{where}: unknown key '{key}' (allowed: hand, name, time_s)")
            t, name = e.get("time_s"), e.get("name")
            ok = True
            if not _num(t) or t < 0:
                problems.append(f"{where}: 'time_s' must be a number of seconds, 0 or more, got {t!r}")
                ok = False
            if name not in LABELLED_EVENTS:
                problems.append(f"{where}: 'name' must be one of {', '.join(LABELLED_EVENTS)}, "
                                f"got {name!r}")
                ok = False
            hand = e.get("hand")
            if ok:
                events.append(ExpectedEvent(float(t), name, None if hand is None else str(hand)))
        events.sort(key=lambda e: e.time_s)

    if problems:
        raise LabelsError(f"{path}:\n" + "\n".join(f"  - {p}" for p in problems))
    return Labels(tuple(ordered), None if events is None else tuple(events), scenario,
                  notes if isinstance(notes, str) else "", str(path))


def load_labels(path):
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LabelsError(f"{path}: file not found") from None
    except (OSError, UnicodeDecodeError) as e:
        raise LabelsError(f"{path}: cannot read ({e})") from None
    except yaml.YAMLError as e:
        raise LabelsError(f"{path}: not valid YAML ({e})") from None
    return parse_labels(data, path)


def labels_path_for(video):
    video = Path(video)
    return video.with_name(video.stem + ".labels.yaml")


# --- what one run recorded ------------------------------------------------------------

@dataclass
class FrameRecord:
    t_s: float                      # video time of the frame
    ids: tuple                      # published hand ids
    positions: dict                 # id -> (x, y) published (smoothed, mapped), 0-1
    raw: dict                       # id -> (x, y) raw fingertip from the tracker, 0-1
    sizes_px: dict                  # id -> hand size: diagonal of its landmark box, pixels
    stage_ms: dict                  # stage -> ms, including "capture"
    delay_ms: float                 # capture + pipeline: frame decoded -> published
    skipped: int = 0

    @property
    def n_hands(self):
        return len(self.ids)


@dataclass
class VideoRun:
    name: str
    path: str
    mode: str = "fast"              # "fast" (every frame, as fast as possible) or "realtime"
    video_fps: float | None = None
    frame_size: tuple | None = None
    frames: list = field(default_factory=list)
    events: list = field(default_factory=list)     # (t_s, name, hand_id, x, y)
    wall_s: float = 0.0
    labels: Labels | None = None
    labels_error: str | None = None
    error: str | None = None
    memory_mb: tuple | None = None   # (before, after) resident memory of this process
    roi: tuple | None = None
    max_hands: int | None = None


class Collector:
    """Stands in for publisher.Publisher: keeps what would have been sent."""

    client_count = 0

    def __init__(self):
        self.frames, self.events = [], []

    def publish_frame(self, timestamp_ms, hands):
        self.frames.append((timestamp_ms, list(hands)))

    def publish_event(self, name, hand_id, x, y, timestamp_ms):
        self.events.append((timestamp_ms, name, hand_id, x, y))


def memory_mb():
    """Resident memory of this process in MB, or None if it cannot be read."""
    try:
        import psutil
        return psutil.Process().memory_info().rss / 2**20
    except ImportError:
        pass
    if sys.platform == "win32":
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(k32.GetCurrentProcess()), ctypes.byref(c), c.cb)
            return c.WorkingSetSize / 2**20 if ok else None
        except (AttributeError, OSError):
            return None
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except ImportError:
        return None


class _TimedSource:
    """Wraps capture.VideoSource and measures how long read() takes (decoding),
    without the waiting that realtime mode does to keep the video's speed."""

    def __init__(self, video, slept):
        self.video, self.slept = video, slept
        self.last_ms = 0.0

    def read(self):
        before_sleep = self.slept[0]
        start = time.perf_counter()
        frame = self.video.read()
        self.last_ms = max((time.perf_counter() - start - (self.slept[0] - before_sleep)) * 1000, 0)
        return frame


def _hand_size_px(hand, width, height):
    x = hand.landmarks[:, 0] * width
    y = hand.landmarks[:, 1] * height
    return float(math.hypot(x.max() - x.min(), y.max() - y.min()))


def run_video(path, config, *, labels=None, labels_error=None, realtime=False,
              make_detector=None):
    """Run the real pipeline on one video file. Never raises for a bad video: the
    problem is in VideoRun.error. make_detector(config): replacement for tests."""
    from actions import ActionDetector
    from capture import CaptureError, VideoSource
    from detector import HandDetector
    from pipeline import Pipeline
    from smoothing import HandSmoother
    from tracker import HandTracker

    path = Path(path)
    run = VideoRun(path.name, str(path), "realtime" if realtime else "fast",
                   labels=labels, labels_error=labels_error,
                   roi=tuple(config.roi), max_hands=config.max_hands)
    slept = [0.0]

    def sleep(seconds):
        slept[0] += seconds
        time.sleep(seconds)

    video = VideoSource(str(path), video_mode="realtime" if realtime else "every_frame",
                        sleep=sleep)
    detector = None
    before = memory_mb()
    try:
        video.open()
        run.video_fps, run.frame_size = video.video_fps, video.frame_size
        detector = (make_detector(config) if make_detector else
                    HandDetector(config.model_path, config.max_hands, roi=config.roi))
        collector = Collector()
        source = _TimedSource(video, slept)
        pipeline = Pipeline(source, detector, HandTracker(), HandSmoother.from_config(config),
                            ActionDetector.from_config(config), collector)
        width, height = run.frame_size or (1, 1)
        start = time.perf_counter()
        while (result := pipeline.step()) is not None:
            capture_ms = source.last_ms
            smoothed = {t.id: t.hand for t in result.smoothed}
            run.frames.append(FrameRecord(
                t_s=result.frame.timestamp_ms / 1000,
                ids=tuple(h.id for h in result.hands),
                positions={h.id: (h.x, h.y) for h in result.hands},
                raw={t.id: t.hand.index_tip for t in result.tracked},
                sizes_px={i: _hand_size_px(h, width, height) for i, h in smoothed.items()},
                stage_ms={"capture": capture_ms, **result.stage_ms},
                delay_ms=capture_ms + result.delay_ms,
                skipped=result.skipped))
            for e in result.events:
                run.events.append((e.timestamp_ms / 1000, e.name, e.hand_id, e.x, e.y))
        run.wall_s = time.perf_counter() - start - slept[0] if not realtime else \
            time.perf_counter() - start
        if not run.frames:
            run.error = "the video has no frames"
    except CaptureError as e:
        run.error = str(e)
    except Exception as e:                      # a broken file must not stop the others
        run.error = f"{type(e).__name__}: {e}"
    finally:
        video.close()
        if detector is not None:
            detector.close()
    run.memory_mb = (before, memory_mb())
    return run


# --- metrics --------------------------------------------------------------------------------

def percentile(values, p):
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(p / 100 * len(ordered)) - 1, 0)]


def mean(values):
    return sum(values) / len(values) if values else None


def _std(values):
    m = mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / len(values))


def frames_in(frames, segment, margin_s=DEFAULT_MARGIN_S):
    """The frames inside the segment, without margin_s at each end. A segment
    shorter than two margins is used whole."""
    start, end = segment.start_s + margin_s, segment.end_s - margin_s
    if end <= start:
        start, end = segment.start_s, segment.end_s
    return [f for f in frames if start <= f.t_s < end]


def jitter(frames, frame_size, use="positions"):
    """Per hand id with enough frames: std of x and y (0-1 units and pixels) and as a
    percentage of the hand size. use: "positions" (what the game got) or "raw"."""
    width, height = frame_size or (1, 1)
    by_id = {}
    for f in frames:
        for i, p in getattr(f, use).items():
            by_id.setdefault(i, []).append((p, f.sizes_px.get(i)))
    out = {}
    for i, samples in by_id.items():
        if len(samples) < MIN_JITTER_FRAMES:
            continue
        xs = [p[0] for p, _ in samples]
        ys = [p[1] for p, _ in samples]
        sx, sy = _std(xs), _std(ys)
        sizes = [s for _, s in samples if s]
        size = percentile(sizes, 50) if sizes else None
        px = math.hypot(sx * width, sy * height)
        out[i] = {"frames": len(samples), "std_x": sx, "std_y": sy, "std_px": px,
                  "hand_size_px": size, "percent_of_hand": 100 * px / size if size else None}
    return out


def segment_metrics(frames, segment, frame_size=None, margin_s=DEFAULT_MARGIN_S):
    used = frames_in(frames, segment, margin_s)
    n = len(used)
    exact = sum(1 for f in used if f.n_hands == segment.expected_hands)
    missed = sum(1 for f in used if f.n_hands < segment.expected_hands)
    extra = sum(1 for f in used if f.n_hands > segment.expected_hands)
    ids = {i for f in used for i in f.ids}
    out = {
        "segment": segment.label, "start_s": segment.start_s, "end_s": segment.end_s,
        "expected_hands": segment.expected_hands, "side": segment.side, "still": segment.still,
        "note": segment.note, "frames": n,
        "detection_rate": exact / n if n else None,
        "missed_frames": missed, "extra_frames": extra,
        "ids_seen": len(ids),
        "id_changes": max(len(ids) - segment.expected_hands, 0),
        "average_hands": mean([f.n_hands for f in used]),
    }
    if segment.still:
        out["jitter"] = jitter(used, frame_size, "positions")
        out["jitter_raw"] = jitter(used, frame_size, "raw")
    return out


def match_events(expected, produced, window_s=EVENT_WINDOW_S):
    """Expected events vs produced (t_s, name, ...) events of the labelled names.
    Each expected event matches at most one produced event of the same name within
    +-window_s, closest pairs first. Returns matched, missed and extra lists."""
    produced = [p for p in produced if p[1] in LABELLED_EVENTS]
    pairs = sorted(((abs(p[0] - e.time_s), ei, pi)
                    for ei, e in enumerate(expected) for pi, p in enumerate(produced)
                    if p[1] == e.name and abs(p[0] - e.time_s) <= window_s + 1e-9),
                   key=lambda x: x[0])
    used_e, used_p, matched = set(), set(), []
    for dt, ei, pi in pairs:
        if ei in used_e or pi in used_p:
            continue
        used_e.add(ei)
        used_p.add(pi)
        e, p = expected[ei], produced[pi]
        matched.append({"name": e.name, "expected_s": e.time_s, "got_s": p[0],
                        "offset_ms": round((p[0] - e.time_s) * 1000), "hand": e.hand,
                        "hand_id": p[2]})
    missed = [{"name": e.name, "expected_s": e.time_s, "hand": e.hand}
              for i, e in enumerate(expected) if i not in used_e]
    extra = [{"name": p[1], "got_s": p[0], "hand_id": p[2]}
             for i, p in enumerate(produced) if i not in used_p]
    return {"matched": sorted(matched, key=lambda m: m["expected_s"]), "missed": missed,
            "extra": extra}


def timing_metrics(run):
    frames = run.frames
    out = {}
    for stage in STAGES:
        values = [f.stage_ms.get(stage, 0.0) for f in frames]
        out[stage] = {"mean": mean(values), "p95": percentile(values, 95)}
    delays = [f.delay_ms for f in frames]
    out["processing"] = {"mean": mean(delays), "p95": percentile(delays, 95)}
    return out


def hands_over_time(frames, bucket_s=1.0):
    """Most hands seen in each bucket_s of video time: a list of ints."""
    if not frames:
        return []
    out = [0] * (int(frames[-1].t_s // bucket_s) + 1)
    for f in frames:
        b = int(f.t_s // bucket_s)
        out[b] = max(out[b], f.n_hands)
    return out


def video_metrics(run, margin_s=DEFAULT_MARGIN_S):
    m = {"name": run.name, "path": run.path, "mode": run.mode, "error": run.error,
         "labels_error": run.labels_error, "labelled": run.labels is not None,
         "scenario": run.labels.scenario if run.labels else None,
         "video_fps": run.video_fps, "frame_size": run.frame_size, "roi": run.roi,
         "max_hands": run.max_hands, "frames": len(run.frames), "wall_s": run.wall_s,
         "memory_mb": run.memory_mb}
    if run.error and not run.frames:
        return m
    m["fps"] = len(run.frames) / run.wall_s if run.wall_s > 0 else None
    m["skipped_frames"] = sum(f.skipped for f in run.frames)
    m["timing"] = timing_metrics(run)
    m["hands_over_time"] = hands_over_time(run.frames)
    m["max_hands_seen"] = max((f.n_hands for f in run.frames), default=0)
    m["total_ids"] = len({i for f in run.frames for i in f.ids})
    sizes = [s for f in run.frames for s in f.sizes_px.values()]
    m["hand_size_px"] = ({"min": min(sizes), "p5": percentile(sizes, 5),
                          "median": percentile(sizes, 50)} if sizes else None)
    m["events_produced"] = {}
    for _, name, *_ in run.events:
        m["events_produced"][name] = m["events_produced"].get(name, 0) + 1
    if run.labels is None:
        return m
    segs = [segment_metrics(run.frames, s, run.frame_size, margin_s) for s in run.labels.segments]
    m["segments"] = segs
    with_hands = [s for s in segs if s["expected_hands"] >= 1 and s["frames"]]
    frames_h = sum(s["frames"] for s in with_hands)
    m["detection_rate"] = (sum(s["detection_rate"] * s["frames"] for s in with_hands) / frames_h
                           if frames_h else None)
    labelled_frames = sum(s["frames"] for s in segs)
    m["detection_rate_all"] = (sum((s["detection_rate"] or 0) * s["frames"] for s in segs)
                               / labelled_frames if labelled_frames else None)
    m["missed_frames"] = sum(s["missed_frames"] for s in segs)
    m["extra_frames"] = sum(s["extra_frames"] for s in segs)
    m["id_changes"] = sum(s["id_changes"] for s in segs)
    if run.labels.events is not None:
        m["events"] = match_events(list(run.labels.events), run.events)
    return m


# --- targets and risks --------------------------------------------------------------------

def _fmt(v, spec=".1f", none="-"):
    return none if v is None else format(v, spec)


def _pct(v):
    return "-" if v is None else f"{100 * v:.1f} %"


def _weighted_rate(segs):
    n = sum(s["frames"] for s in segs)
    return (sum(s["detection_rate"] * s["frames"] for s in segs if s["frames"]) / n) if n else None


def targets(all_metrics):
    """Rows (target, result, status) against the project's targets."""
    ok = [m for m in all_metrics if m.get("fps") is not None]
    labelled = [m for m in ok if m.get("labelled")]
    rows = []
    if ok:
        worst = min(ok, key=lambda m: m["fps"])
        rows.append(("At least 20 FPS processed",
                     f"lowest {worst['fps']:.1f} FPS ({worst['name']}, {worst['mode']} mode)",
                     "PASS" if worst["fps"] >= TARGET_FPS else "FAIL"))
        p95 = max(m["timing"]["processing"]["p95"] for m in ok)
        rows.append(("Under 150 ms camera to message",
                     f"processing only: worst p95 {p95:.0f} ms; camera, network and display "
                     "not included (measure with scripts/delay_counter.py)",
                     "PARTLY: processing " + ("within" if p95 < TARGET_DELAY_MS else "OVER")
                     + " 150 ms"))
    else:
        rows.append(("At least 20 FPS processed", "no video could be processed", "NO DATA"))
        rows.append(("Under 150 ms camera to message", "no video could be processed", "NO DATA"))
    segs = [s for m in labelled for s in m.get("segments", [])
            if s["expected_hands"] >= 1 and s["frames"]]
    rate = _weighted_rate(segs)
    rows.append(("Hand detected in 95 % of frames where expected",
                 f"{_pct(rate)} of {sum(s['frames'] for s in segs)} labelled frames"
                 if rate is not None else "no labelled frames with hands",
                 "NO DATA" if rate is None else "PASS" if rate >= TARGET_DETECTION else "FAIL"))
    if segs:
        changes = sum(s["id_changes"] for s in segs)
        rows.append(("No ID changes while a hand stays in view", f"{changes} ID changes",
                     "PASS" if changes == 0 else "FAIL"))
    else:
        rows.append(("No ID changes while a hand stays in view",
                     "no labelled frames with hands", "NO DATA"))
    ev = [m["events"] for m in labelled if "events" in m]
    sel_exp = sum(1 for e in ev for x in e["matched"] + e["missed"] if x["name"] == "select")
    if ev and sel_exp:
        matched = sum(1 for e in ev for x in e["matched"] if x["name"] == "select")
        extra = sum(1 for e in ev for x in e["extra"] if x["name"] == "select")
        rows.append(("Select events matched", f"{matched} of {sel_exp} matched (+-500 ms), "
                     f"{extra} extra", "PASS" if matched == sel_exp and extra == 0 else "FAIL"))
    else:
        rows.append(("Select events matched", "no labelled select events", "NO DATA"))
    return rows


LIGHT_WORDS = ("light", "dim", "dark", "lamp", "bright", "sun", "projector", "projected", "shadow")


def risks(all_metrics):
    """Text per risk (a)-(e), with numbers where there is data."""
    ok = [m for m in all_metrics if m.get("fps") is not None]
    labelled = [m for m in ok if m.get("labelled")]
    segs = [(m, s) for m in labelled for s in m.get("segments", []) if s["frames"]]
    out = {}

    # (a) small hands
    lines = []
    with_hands = [s for _, s in segs if s["expected_hands"] >= 1]
    sizes = [m["hand_size_px"] for m in ok if m.get("hand_size_px")]
    if with_hands:
        lines.append(f"Detection rate where hands were expected: {_pct(_weighted_rate(with_hands))} "
                     f"({sum(s['frames'] for s in with_hands)} frames, "
                     f"{sum(s['missed_frames'] for s in with_hands)} with a hand missing).")
    if sizes:
        smallest = min(s["min"] for s in sizes)
        p5 = min(s["p5"] for s in sizes)
        lines.append(f"Size of the hands that were found (diagonal of the hand, pixels): "
                     f"smallest {smallest:.0f}, 5th percentile {p5:.0f}. Hands much smaller than "
                     "the smallest found are likely to be missed.")
    for m in ok:
        rois = m.get("roi")
        if rois and tuple(rois) != (0.0, 0.0, 1.0, 1.0):
            lines.append(f"{m['name']}: run with the table area roi={tuple(rois)}.")
    out["a"] = lines or ["No data: record S1 and S3 (docs/test-protocol.md)."]

    # (b) rotated hands from 4 sides
    lines = []
    for side in SIDES:
        s_side = [s for _, s in segs if s["side"] == side and s["expected_hands"] >= 1]
        if s_side:
            lines.append(f"From the {side}: {_pct(_weighted_rate(s_side))} of "
                         f"{sum(s['frames'] for s in s_side)} frames, "
                         f"{sum(s['id_changes'] for s in s_side)} ID changes.")
    out["b"] = lines or ["No data: label S1 segments with side: top/right/bottom/left."]

    # (c) 8 hands and FPS
    lines = []
    many = [(m, s) for m, s in segs if s["expected_hands"] >= 5]
    if many:
        lines.append(f"Segments with 5-8 hands: {_pct(_weighted_rate([s for _, s in many]))} of "
                     f"{sum(s['frames'] for _, s in many)} frames exact, "
                     f"{sum(s['missed_frames'] for _, s in many)} with hands missing, "
                     f"{sum(s['id_changes'] for _, s in many)} ID changes.")
        for m in {id(m): m for m, _ in many}.values():
            lines.append(f"{m['name']}: {_fmt(m['fps'])} FPS ({m['mode']}), detect "
                         f"{_fmt(m['timing']['detect']['mean'])} ms mean / "
                         f"{_fmt(m['timing']['detect']['p95'])} ms p95, "
                         f"most hands seen {m['max_hands_seen']}.")
    most = max((m["max_hands_seen"] for m in ok), default=0)
    if ok:
        lines.append(f"Most hands seen at once in any video: {most}.")
    out["c"] = lines if many else (lines + ["No labelled segment with 5 or more hands: record S3."]
                                    if ok else ["No data: record S3."])

    # (d) pinch
    if not PINCH_AVAILABLE:
        grabs = sum(1 for m in labelled if "events" in m
                    for x in m["events"]["matched"] + m["events"]["missed"]
                    if x["name"] in ("grab", "release"))
        out["d"] = ["Skipped: this version has no pinch detection, so grab and release "
                    "are never produced."
                    + (f" {grabs} labelled grab/release events count as missed." if grabs else "")]

    # (e) lighting
    lines = []
    lit = [(m, s) for m, s in segs
           if m.get("scenario") == "S7" or any(w in s["note"].lower() for w in LIGHT_WORDS)]
    for m, s in lit:
        jit = ""
        if s.get("jitter"):
            worst = max((j["percent_of_hand"] or 0) for j in s["jitter"].values())
            jit = f", jitter up to {worst:.1f} % of the hand size"
        lines.append(f"{m['name']} {s['segment']}: {_pct(s['detection_rate'])} exact, "
                     f"{s['missed_frames']} missed / {s['extra_frames']} extra frames{jit}.")
    out["e"] = lines or ["No data: record S7 and put the light in each segment's note "
                         "(normal, dim, lamp, projector)."]
    return out


def next_steps(all_metrics):
    """Plain-language suggestions from the numbers."""
    ok = [m for m in all_metrics if m.get("fps") is not None]
    labelled = [m for m in ok if m.get("labelled")]
    out = []
    if not ok:
        return ["Nothing could be processed: check the error under each video."]
    if not labelled:
        out.append("Write labels for the videos (recordings/README.md); without them there "
                   "are no detection, ID or event numbers.")
    slow = [m for m in ok if m["fps"] < TARGET_FPS]
    if slow:
        out.append(f"Too slow ({', '.join(m['name'] for m in slow)}): set the table area with "
                   "scripts/roi_picker.py, lower max_hands to what is needed, or lower the "
                   "camera resolution. Check the 'detect' time: it is usually most of it.")
    for m in labelled:
        for s in m.get("segments", []):
            if s["expected_hands"] and s["frames"] and s["detection_rate"] is not None \
                    and s["detection_rate"] < TARGET_DETECTION:
                hint = (" Hands from that side may need a better camera position."
                        if s["side"] else "")
                out.append(f"{m['name']} {s['segment']}: only {_pct(s['detection_rate'])} "
                           f"detected ({s['missed_frames']} missed, {s['extra_frames']} extra "
                           f"frames). Try the roi, more light, or a higher resolution.{hint}")
            if s["id_changes"]:
                out.append(f"{m['name']} {s['segment']}: {s['id_changes']} ID change(s). "
                           "Look at the video there: a hand lost for more than 300 ms gets a "
                           "new ID; better detection usually fixes it.")
            for name, js in (("published", s.get("jitter") or {}),):
                for hid, j in js.items():
                    if j["percent_of_hand"] and j["percent_of_hand"] > 2.0:
                        out.append(f"{m['name']} {s['segment']}: hand #{hid} shakes "
                                   f"{j['percent_of_hand']:.1f} % of its size while still. "
                                   "Lower smoothing_min_cutoff (scripts/tune_smoothing.py).")
        ev = m.get("events")
        if ev:
            missed = [x for x in ev["missed"] if x["name"] == "select"]
            extra = [x for x in ev["extra"] if x["name"] == "select"]
            if missed:
                out.append(f"{m['name']}: {len(missed)} select(s) missed. If the finger was "
                           "held still, raise hold_radius a little or check detection there.")
            if extra:
                out.append(f"{m['name']}: {len(extra)} extra select(s). Raise hold_seconds or "
                           "lower hold_radius if fingers resting by accident select.")
    p95 = max(m["timing"]["processing"]["p95"] for m in ok)
    out.append(f"Measure the full camera-to-message delay once with scripts/delay_counter.py "
               f"(processing alone is {p95:.0f} ms at the 95th percentile).")
    if not PINCH_AVAILABLE:
        out.append("Pinch grab/release is not implemented in v1.0.0, so risk (d) is untested.")
    return out


# --- the report ---------------------------------------------------------------------------

def _spark(values):
    """Hands per second as digits, 60 per line."""
    text = "".join(str(min(v, 9)) for v in values)
    return "\n".join(text[i:i + 60] for i in range(0, len(text), 60)) or "-"


def render_report(all_metrics, settings):
    L = ["# Evaluation report", "",
         f"Run {settings.get('time', '')}; mode **{settings.get('mode')}** "
         f"({'frames at the video speed, late ones skipped' if settings.get('mode') == 'realtime' else 'every frame, as fast as possible'}); "
         f"max_hands {settings.get('max_hands')}; roi {settings.get('roi')}; "
         f"segment margin {settings.get('margin_s')} s; config {settings.get('config')}.", "",
         "Only processing time is measured here; the camera, network and display delays come "
         "on top (docs/test-protocol.md).", ""]
    L += ["## Targets", "", "| Target | Result | Status |", "|---|---|---|"]
    for target, result, status in targets(all_metrics):
        L.append(f"| {target} | {result} | {status} |")
    L += ["", "## Risks", ""]
    names = {"a": "(a) Small hands in a wide top view", "b": "(b) Rotated hands from 4 sides",
             "c": "(c) 8 hands at once and FPS", "d": "(d) Pinch grab/release from above",
             "e": "(e) Lighting changes"}
    r = risks(all_metrics)
    for key, title in names.items():
        L += [f"### {title}", ""] + [f"- {line}" for line in r.get(key, ["-"])] + [""]
    L += ["## Videos", "", "| Video | Labels | Frames | FPS | Detect ms (mean/p95) | "
          "Processing ms (p95) | Detection | ID changes | Events matched/missed/extra |",
          "|---|---|---|---|---|---|---|---|---|"]
    for m in all_metrics:
        if m.get("fps") is None:
            L.append(f"| {m['name']} | - | - | - | - | - | - | - | **error:** {m['error']} |")
            continue
        lab = "yes" if m["labelled"] else ("**labels error**" if m["labels_error"] else "unlabelled")
        ev = m.get("events")
        evs = (f"{len(ev['matched'])}/{len(ev['missed'])}/{len(ev['extra'])}" if ev else "-")
        L.append(f"| {m['name']} | {lab} | {m['frames']} | {_fmt(m['fps'])} | "
                 f"{_fmt(m['timing']['detect']['mean'])}/{_fmt(m['timing']['detect']['p95'])} | "
                 f"{_fmt(m['timing']['processing']['p95'], '.0f')} | "
                 f"{_pct(m.get('detection_rate'))} | {m.get('id_changes', '-')} | {evs} |")
    L.append("")
    for m in all_metrics:
        L += video_section(m)
    L += ["## What to change next", ""] + [f"{i}. {t}" for i, t in
                                           enumerate(next_steps(all_metrics), 1)] + [""]
    return "\n".join(L)


def video_section(m):
    L = [f"## {m['name']}", ""]
    if m.get("scenario"):
        L.append(f"Scenario {m['scenario']}.")
    if m.get("labels_error"):
        L += ["**Labels file not used** (the video is evaluated as unlabelled):", "", "```",
              m["labels_error"], "```", ""]
    elif not m.get("labelled"):
        L.append("**Unlabelled**: no labels file next to the video "
                 "(<name>.labels.yaml); only speed and hands over time.")
    if m.get("fps") is None:
        return L + ["", f"**Could not be processed:** {m['error']}", ""]
    w, h = m["frame_size"] or (0, 0)
    mem = m.get("memory_mb") or (None, None)
    L += ["", f"{w}x{h}, {_fmt(m['video_fps'], 'g')} FPS video, {m['frames']} frames processed "
          f"in {m['wall_s']:.1f} s: **{m['fps']:.1f} FPS** ({m['mode']}); "
          f"{m['skipped_frames']} frames skipped. Memory {_fmt(mem[0], '.0f')} -> "
          f"{_fmt(mem[1], '.0f')} MB.", "",
          "| Stage | mean ms | p95 ms |", "|---|---|---|"]
    for stage in STAGES + ("processing",):
        t = m["timing"][stage]
        L.append(f"| {stage} | {_fmt(t['mean'], '.2f')} | {_fmt(t['p95'], '.2f')} |")
    hs = m.get("hand_size_px")
    L += ["", f"Most hands at once: {m['max_hands_seen']}; IDs given: {m['total_ids']}; "
          + (f"hand size {hs['min']:.0f}-{hs['median']:.0f} px (smallest-median); " if hs else "")
          + "events produced: "
          + (", ".join(f"{k} {v}" for k, v in sorted(m["events_produced"].items())) or "none")
          + ".", "", "Hands per second (most in each second):", "", "```",
          _spark(m["hands_over_time"]), "```", ""]
    if m.get("segments"):
        L += ["| Segment | Frames | Exact | Missed | Extra | IDs seen | ID changes | Jitter (published / raw) |",
              "|---|---|---|---|---|---|---|---|"]
        for s in m["segments"]:
            jit = "-"
            if s.get("still"):
                parts = []
                for hid, j in sorted(s["jitter"].items()):
                    raw = s["jitter_raw"].get(hid)
                    parts.append(f"#{hid}: x {j['std_x']:.4f} y {j['std_y']:.4f} "
                                 f"({_fmt(j['percent_of_hand'])} % of hand) / "
                                 f"{_fmt(raw and raw['percent_of_hand'])} %")
                jit = "; ".join(parts) or "too few frames"
            L.append(f"| {s['segment']} | {s['frames']} | {_pct(s['detection_rate'])} | "
                     f"{s['missed_frames']} | {s['extra_frames']} | {s['ids_seen']} | "
                     f"{s['id_changes']} | {jit} |")
        L.append("")
    ev = m.get("events")
    if ev is not None:
        L += ["Events (+-500 ms):", ""]
        for x in ev["matched"]:
            L.append(f"- matched {x['name']} at {x['expected_s']:.2f} s "
                     f"({x['offset_ms']:+d} ms, hand #{x['hand_id']}"
                     + (f", labelled {x['hand']}" if x["hand"] else "") + ")")
        for x in ev["missed"]:
            L.append(f"- **missed** {x['name']} at {x['expected_s']:.2f} s"
                     + (f" ({x['hand']})" if x["hand"] else ""))
        for x in ev["extra"]:
            L.append(f"- **extra** {x['name']} at {x['got_s']:.2f} s (hand #{x['hand_id']})")
        if not (ev["matched"] or ev["missed"] or ev["extra"]):
            L.append("- none expected, none produced")
        L.append("")
    elif m.get("labelled"):
        L += ["Events not labelled (no 'events:' in the labels file).", ""]
    return L


def write_report(out_dir, all_metrics, settings):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(render_report(all_metrics, settings), encoding="utf-8")
    payload = {"settings": settings, "targets": [dict(zip(("target", "result", "status"), r))
                                                 for r in targets(all_metrics)],
               "risks": risks(all_metrics), "next_steps": next_steps(all_metrics),
               "videos": all_metrics}
    (out_dir / "metrics.json").write_text(json.dumps(payload, indent=1, default=str),
                                          encoding="utf-8")
    return out_dir / "report.md"


def default_out_dir(root):
    return Path(root) / "recordings" / "reports" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")

