"""Evaluation toolkit (evaluation.py, scripts/evaluate.py, record_video.py,
delay_counter.py) without a camera or real recordings."""

import io
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

import evaluation as ev
from detector import Hand
from evaluation import (ExpectedEvent, FrameRecord, Labels, LabelsError, Segment, VideoRun,
                        load_labels, match_events, parse_labels, segment_metrics,
                        video_metrics, write_report)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import delay_counter  # noqa: E402
import evaluate  # noqa: E402
import record_video  # noqa: E402

FPS = 30


# --- helpers -----------------------------------------------------------------------------

def frame(t, ids=(), pos=None, size=100.0, stage_ms=None):
    """A FrameRecord at t seconds with the given hand ids, all at pos (or 0.5, 0.5)."""
    pos = pos or {}
    positions = {i: pos.get(i, (0.5, 0.5)) for i in ids}
    return FrameRecord(t_s=t, ids=tuple(ids), positions=positions, raw=dict(positions),
                       sizes_px={i: size for i in ids},
                       stage_ms=stage_ms or {s: 1.0 for s in ev.STAGES}, delay_ms=7.0)


def frames(start, end, ids, fps=FPS, **kw):
    n = round((end - start) * fps)
    return [frame(start + k / fps, ids, **kw) for k in range(n)]


def run_with(frame_list, labels=None, events=(), name="clip.mp4", fps_wall=None):
    run = VideoRun(name, name, video_fps=FPS, frame_size=(640, 480), frames=frame_list,
                   events=list(events), labels=labels, roi=(0.0, 0.0, 1.0, 1.0), max_hands=4)
    run.wall_s = len(frame_list) / (fps_wall or FPS)
    return run


# --- labels ------------------------------------------------------------------------------

def test_labels_example_file_is_valid():
    labels = load_labels(ROOT / "recordings" / "labels.example.yaml")
    assert labels.scenario == "S4"
    assert len(labels.segments) == 22
    assert sum(s.still for s in labels.segments) == 9
    assert [e.name for e in labels.events] == ["select"] * 9
    assert {s.side for s in labels.segments} == {None, "bottom", "left"}


def test_labels_minimal_and_optional_fields():
    labels = parse_labels({"segments": [{"start_s": 1, "end_s": 2.5, "expected_hands": 2}]})
    assert labels.segments == (Segment(1.0, 2.5, 2),)
    assert labels.events is None            # events not labelled: not checked
    labels = parse_labels({"segments": [], "events": []})
    assert labels.events == ()
    labels = parse_labels({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 1,
                                         "side": "left", "still": True, "note": "x"}],
                           "events": [{"time_s": 3, "name": "grab", "hand": "L"},
                                      {"time_s": 1, "name": "select"}]})
    assert labels.segments[0] == Segment(0.0, 1.0, 1, "left", True, "x")
    assert [e.time_s for e in labels.events] == [1.0, 3.0]          # sorted
    assert labels.events[1] == ExpectedEvent(3.0, "grab", "L")


@pytest.mark.parametrize("data, message", [
    (["not", "a", "dict"], "expected 'segments:'"),
    ({}, "missing 'segments'"),
    ({"segments": "x"}, "'segments' must be a list"),
    ({"segments": [{"end_s": 1, "expected_hands": 1}]}, "missing 'start_s'"),
    ({"segments": [{"start_s": -1, "end_s": 1, "expected_hands": 1}]}, "'start_s' must be"),
    ({"segments": [{"start_s": 2, "end_s": 1, "expected_hands": 1}]}, "must be after start_s"),
    ({"segments": [{"start_s": 0, "end_s": 1}]}, "missing 'expected_hands'"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 9}]}, "whole number 0-8"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 1.5}]}, "whole number 0-8"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": True}]}, "whole number 0-8"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 1, "side": "front"}]},
     "'side' must be one of top, right, bottom, left"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 1, "still": "yes"}]},
     "'still' must be true or false"),
    ({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 1, "hands": 2}]},
     "unknown key 'hands'"),
    ({"segments": [{"start_s": 0, "end_s": 2, "expected_hands": 1},
                   {"start_s": 1, "end_s": 3, "expected_hands": 1}]}, "overlap"),
    ({"segments": [], "events": [{"time_s": 1, "name": "click"}]}, "'name' must be one of"),
    ({"segments": [], "events": [{"name": "select"}]}, "'time_s' must be"),
    ({"segments": [], "events": [{"time_s": 1, "name": "hold_start"}]}, "'name' must be one of"),
    ({"segments": [], "events": "x"}, "'events' must be a list"),
    ({"segments": [], "scenario": "S10"}, "'scenario' must be one of S1-S9"),
    ({"segments": [], "speed": 1}, "unknown key 'speed'"),
])
def test_labels_problems_are_reported(data, message):
    with pytest.raises(LabelsError, match=message):
        parse_labels(data, "x.labels.yaml")


def test_labels_lists_every_problem_and_the_file(tmp_path):
    with pytest.raises(LabelsError) as e:
        parse_labels({"segments": [{"start_s": 0, "end_s": 1, "expected_hands": 10},
                                   {"start_s": 1, "end_s": 2, "expected_hands": 1, "side": "x"}],
                      "events": [{"time_s": 1, "name": "tap"}]}, "s1.labels.yaml")
    text = str(e.value)
    assert text.startswith("s1.labels.yaml:")
    assert "segment 1" in text and "segment 2" in text and "event 1" in text


def test_load_labels_file_errors(tmp_path):
    with pytest.raises(LabelsError, match="file not found"):
        load_labels(tmp_path / "missing.labels.yaml")
    bad = tmp_path / "bad.labels.yaml"
    bad.write_text("segments: [ {start_s: 0", encoding="utf-8")
    with pytest.raises(LabelsError, match="not valid YAML"):
        load_labels(bad)
    # an unquoted comma inside a flow mapping becomes a stray key: caught too
    bad.write_text("segments:\n  - {start_s: 0, end_s: 1, expected_hands: 0, note: a, b}\n",
                   encoding="utf-8")
    with pytest.raises(LabelsError, match="unknown key 'b'"):
        load_labels(bad)


def test_labels_path_for():
    assert ev.labels_path_for(Path("recordings/s1.mp4")) == Path("recordings/s1.labels.yaml")


# --- metrics -----------------------------------------------------------------------------

def test_detection_rate_missed_and_extra_frames():
    # 1 hand expected 0-4 s: 60 frames with 1 hand, 30 with none, 30 with 2
    f = frames(0, 2, [1]) + frames(2, 3, []) + frames(3, 4, [1, 2])
    m = segment_metrics(f, Segment(0, 4, 1), margin_s=0)
    assert m["frames"] == 120
    assert m["detection_rate"] == pytest.approx(0.5)
    assert m["missed_frames"] == 30
    assert m["extra_frames"] == 30


def test_margin_leaves_out_segment_ends():
    # the hand comes in 0.1 s late and leaves 0.1 s early: not counted with a 0.25 s margin
    f = frames(0, 0.1, []) + frames(0.1, 1.9, [1]) + frames(1.9, 2, [])
    m = segment_metrics(f, Segment(0, 2, 1))
    assert m["detection_rate"] == 1.0
    assert m["frames"] == 45                        # 0.25-1.75 s
    assert segment_metrics(f, Segment(0, 2, 1), margin_s=0)["missed_frames"] == 6
    # a segment shorter than two margins is used whole
    assert segment_metrics(f, Segment(0.5, 0.7, 1))["frames"] == 6


def test_zero_hand_segment_counts_false_hands_as_extra():
    f = frames(0, 1, []) + frames(1, 2, [7])
    m = segment_metrics(f, Segment(0, 2, 0), margin_s=0)
    assert m["detection_rate"] == pytest.approx(0.5)
    assert m["extra_frames"] == 30 and m["missed_frames"] == 0


def test_id_changes_count_new_ids_beyond_expected():
    seg = Segment(0, 3, 2)
    stable = frames(0, 3, [1, 2])
    assert segment_metrics(stable, seg, margin_s=0)["id_changes"] == 0
    # hand 2 is lost and comes back as 3, then as 4: 2 ID changes
    swapped = frames(0, 1, [1, 2]) + frames(1, 2, [1, 3]) + frames(2, 3, [1, 4])
    m = segment_metrics(swapped, seg, margin_s=0)
    assert m["ids_seen"] == 4 and m["id_changes"] == 2
    # fewer hands found than expected is not an ID change (it is missed frames)
    assert segment_metrics(frames(0, 3, [1]), seg, margin_s=0)["id_changes"] == 0


def test_jitter_in_camera_units_and_percent_of_hand():
    rng = np.random.default_rng(0)
    f = []
    for k in range(90):
        x, y = 0.5 + rng.normal(0, 0.002), 0.4 + rng.normal(0, 0.001)
        f.append(frame(k / FPS, [5], pos={5: (x, y)}, size=200.0))
    m = segment_metrics(f, Segment(0, 3, 1, still=True), frame_size=(640, 480), margin_s=0)
    j = m["jitter"][5]
    xs = [r.positions[5][0] for r in f]
    ys = [r.positions[5][1] for r in f]
    assert j["std_x"] == pytest.approx(np.std(xs))
    assert j["std_y"] == pytest.approx(np.std(ys))
    px = np.hypot(np.std(xs) * 640, np.std(ys) * 480)
    assert j["std_px"] == pytest.approx(px)
    assert j["hand_size_px"] == 200.0
    assert j["percent_of_hand"] == pytest.approx(100 * px / 200)
    assert m["jitter_raw"][5]["std_x"] == pytest.approx(np.std(xs))


def test_jitter_only_in_still_segments_and_with_enough_frames():
    f = frames(0, 3, [1])
    assert "jitter" not in segment_metrics(f, Segment(0, 3, 1), margin_s=0)
    short = frames(0, 0.2, [1])                     # 6 frames < MIN_JITTER_FRAMES
    assert segment_metrics(short, Segment(0, 0.2, 1, still=True), margin_s=0)["jitter"] == {}
    exact = segment_metrics(f, Segment(0, 3, 1, still=True), (640, 480), margin_s=0)
    assert exact["jitter"][1]["std_px"] == 0.0


def test_event_matching_within_500_ms():
    expected = [ExpectedEvent(2.0, "select"), ExpectedEvent(5.0, "select"),
                ExpectedEvent(8.0, "select"), ExpectedEvent(9.0, "grab")]
    produced = [(2.4, "select", 1, 0.5, 0.5),      # +400 ms: matched
                (5.6, "select", 1, 0.5, 0.5),      # +600 ms: too late -> extra, and 5.0 missed
                (7.5, "select", 2, 0.5, 0.5),      # -500 ms exactly: matched
                (9.0, "select", 2, 0.5, 0.5),      # wrong name for the grab -> extra
                (3.0, "hold_start", 1, 0.5, 0.5)]  # not a labelled event name: ignored
    r = match_events(expected, produced)
    assert [(m["expected_s"], m["offset_ms"]) for m in r["matched"]] == [(2.0, 400), (8.0, -500)]
    assert [(m["name"], m["expected_s"]) for m in r["missed"]] == [("select", 5.0),
                                                                  ("grab", 9.0)]
    assert sorted(x["got_s"] for x in r["extra"]) == [5.6, 9.0]


def test_event_matching_one_to_one_closest_first():
    expected = [ExpectedEvent(1.0, "select"), ExpectedEvent(1.6, "select")]
    produced = [(1.5, "select", 1, 0, 0), (1.1, "select", 1, 0, 0), (1.15, "select", 1, 0, 0)]
    r = match_events(expected, produced)
    assert {(m["expected_s"], m["got_s"]) for m in r["matched"]} == {(1.0, 1.1), (1.6, 1.5)}
    assert [x["got_s"] for x in r["extra"]] == [1.15]
    assert match_events([], produced)["extra"] and not match_events(expected, [])["matched"]


def test_percentile_and_timing():
    assert ev.percentile([], 95) is None
    assert ev.percentile(list(range(1, 101)), 95) == 95
    assert ev.percentile([3, 1, 2], 50) == 2
    f = [frame(k / FPS, [], stage_ms={**{s: 1.0 for s in ev.STAGES}, "detect": float(k)})
         for k in range(100)]
    t = ev.timing_metrics(run_with(f))
    assert t["detect"]["mean"] == pytest.approx(49.5)
    assert t["detect"]["p95"] == 94
    assert t["capture"]["mean"] == 1.0
    assert set(t) == set(ev.STAGES) | {"processing"}


def test_hands_over_time():
    f = frames(0, 1, []) + frames(1, 2, [1]) + frames(2, 2.5, [1, 2]) + frames(2.5, 3, [1])
    assert ev.hands_over_time(f) == [0, 1, 2]
    assert ev.hands_over_time([]) == []


def test_video_metrics_labelled():
    labels = Labels((Segment(0, 1, 0), Segment(1, 3, 1, side="left"), Segment(3, 4, 2)),
                    (ExpectedEvent(2.0, "select"),))
    f = frames(0, 1, []) + frames(1, 3, [1]) + frames(3, 4, [1])          # 2nd hand missed
    m = video_metrics(run_with(f, labels, [(2.1, "select", 1, 0.5, 0.5)]), margin_s=0)
    assert m["labelled"] and m["frames"] == 120
    assert m["fps"] == pytest.approx(FPS)
    # detection rate counts segments with hands: 60 of 90 frames
    assert m["detection_rate"] == pytest.approx(60 / 90)
    assert m["detection_rate_all"] == pytest.approx(90 / 120)
    assert m["missed_frames"] == 30 and m["extra_frames"] == 0
    assert m["id_changes"] == 0
    assert len(m["events"]["matched"]) == 1
    assert m["events_produced"] == {"select": 1}
    assert m["max_hands_seen"] == 1 and m["total_ids"] == 1


def test_video_metrics_unlabelled_and_failed():
    m = video_metrics(run_with(frames(0, 2, [1])))
    assert not m["labelled"] and "segments" not in m and "events" not in m
    assert m["fps"] == pytest.approx(FPS) and m["hands_over_time"] == [1, 1]
    bad = VideoRun("bad.mp4", "bad.mp4", error="Video file could not be opened")
    m = video_metrics(bad)
    assert m["error"] and "fps" not in m


# --- targets, risks and the report ---------------------------------------------------

def fake_run_metrics():
    """Metrics of a fake run: one good labelled video, one with problems, one
    unlabelled, one broken."""
    good = Labels((Segment(0, 1, 0), Segment(1, 4, 1, side="bottom"),
                   Segment(4, 6, 1, still=True, note="dim light")),
                  (ExpectedEvent(5.0, "select"),), scenario="S4")
    good_frames = frames(0, 1, []) + frames(1, 6, [1])
    bad = Labels((Segment(0, 2, 8, note="all playing"), Segment(2, 4, 2, side="top")),
                 (ExpectedEvent(1.0, "select"), ExpectedEvent(3.0, "grab")), scenario="S3")
    bad_frames = (frames(0, 2, [1, 2, 3, 4, 5, 6]) + frames(2, 3, [10, 11])
                  + frames(3, 4, [10, 12]))
    return [
        video_metrics(run_with(good_frames, good, [(5.2, "select", 1, 0.5, 0.5)],
                               name="s4_targets.mp4"), margin_s=0),
        video_metrics(run_with(bad_frames, bad, [(3.5, "select", 10, 0.2, 0.2)],
                               name="s3_eight.mp4", fps_wall=12), margin_s=0),
        video_metrics(run_with(frames(0, 3, [1]), name="s9_play.mp4")),
        video_metrics(VideoRun("broken.mp4", "broken.mp4", error="could not be opened")),
    ]


def test_targets_table():
    rows = {t: (r, s) for t, r, s in ev.targets(fake_run_metrics())}
    assert rows["At least 20 FPS processed"][1] == "FAIL"
    assert "s3_eight.mp4" in rows["At least 20 FPS processed"][0]
    assert rows["Under 150 ms camera to message"][1].startswith("PARTLY")
    assert rows["Hand detected in 95 % of frames where expected"][1] == "FAIL"
    assert rows["No ID changes while a hand stays in view"] == ("1 ID changes", "FAIL")
    assert rows["Select events matched"] == ("1 of 2 matched (+-500 ms), 1 extra", "FAIL")


def test_targets_pass_and_no_data():
    labels = Labels((Segment(0, 3, 1),), (ExpectedEvent(1.5, "select"),))
    m = [video_metrics(run_with(frames(0, 3, [1]), labels, [(1.6, "select", 1, 0, 0)],
                                fps_wall=60))]
    assert {s for _, _, s in ev.targets(m)} == {"PASS", "PARTLY: processing within 150 ms"}
    rows = ev.targets([video_metrics(run_with(frames(0, 1, [])))])
    assert [s for _, _, s in rows][2:] == ["NO DATA"] * 3
    # labelled, but no segment with a hand: nothing to say about IDs either
    empty_table = Labels((Segment(0, 1, 0),), ())
    rows = ev.targets([video_metrics(run_with(frames(0, 1, [3]), empty_table))])
    assert [s for _, _, s in rows][2:] == ["NO DATA"] * 3
    assert {s for _, _, s in ev.targets([])} == {"NO DATA"}


def test_risks_have_numbers_or_say_what_to_record():
    r = ev.risks(fake_run_metrics())
    assert set(r) == {"a", "b", "c", "d", "e"}
    assert any("Detection rate" in line for line in r["a"])
    assert any(line.startswith("From the bottom: 100.0 %") for line in r["b"])
    assert "From the top: 100.0 % of 60 frames, 1 ID changes." in r["b"]
    assert any("5-8 hands" in line for line in r["c"])
    assert "no pinch detection" in r["d"][0] and "1 labelled grab/release" in r["d"][0]
    assert any("dim light" in line for line in r["e"])
    empty = ev.risks([])
    assert all(lines for lines in empty.values())
    assert "No data" in empty["a"][0] and "Skipped" in empty["d"][0]


def test_report_files(tmp_path):
    settings = {"time": "2026-12-23T10:00:00", "mode": "fast", "max_hands": 8,
                "roi": (0.0, 0.0, 1.0, 1.0), "config": "config.yaml", "margin_s": 0.25}
    path = write_report(tmp_path / "reports" / "x", fake_run_metrics(), settings)
    text = path.read_text(encoding="utf-8")
    for heading in ("# Evaluation report", "## Targets", "## Risks", "### (a)", "### (b)",
                    "### (c)", "### (d)", "### (e)", "## Videos", "## s4_targets.mp4",
                    "## s3_eight.mp4", "## s9_play.mp4", "## broken.mp4",
                    "## What to change next"):
        assert heading in text, heading
    assert "| At least 20 FPS processed |" in text and "| FAIL |" in text
    assert "**Unlabelled**" in text
    assert "**Could not be processed:** could not be opened" in text
    assert "- matched select at 5.00 s (+200 ms, hand #1)" in text
    assert "- **missed** grab at 3.00 s" in text
    assert "- **extra** select at 3.50 s (hand #10)" in text
    assert "no pinch detection" in text
    # what to change next follows from the numbers
    steps = text.split("## What to change next")[1]
    assert "Too slow (s3_eight.mp4)" in steps
    assert "ID change" in steps and "delay_counter.py" in steps
    data = json.loads((path.parent / "metrics.json").read_text(encoding="utf-8"))
    assert [v["name"] for v in data["videos"]] == ["s4_targets.mp4", "s3_eight.mp4",
                                                  "s9_play.mp4", "broken.mp4"]
    assert data["targets"][0]["status"] == "FAIL"
    assert set(data["risks"]) == {"a", "b", "c", "d", "e"}


def test_report_shows_labels_error():
    m = video_metrics(run_with(frames(0, 1, [])))
    m["labels_error"] = "s1.labels.yaml:\n  - segment 1: missing 'end_s'"
    text = ev.render_report([m], {"mode": "realtime"})
    assert "**Labels file not used**" in text and "missing 'end_s'" in text
    assert "**labels error**" in text


def test_default_out_dir_is_in_ignored_reports_folder():
    out = ev.default_out_dir(ROOT)
    assert out.parent == ROOT / "recordings" / "reports"
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "recordings/*" in gitignore
    assert "!recordings/README.md" in gitignore and "!recordings/labels.example.yaml" in gitignore


# --- end to end on a synthetic video ---------------------------------------------------

COLOUR = (0, 200, 255)     # BGR orange square: the "hand"
W, H = 320, 240


def square_x(t):
    """Where the square is at t seconds: none before 1 s, slides 1-2 s, still 2-3.5 s,
    none after 3.5 s."""
    if t < 1.0 or t >= 3.5:
        return None
    return 0.2 + 0.3 * min(t - 1.0, 1.0)


def write_video(path, seconds=4.5):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (W, H))
    assert writer.isOpened(), "OpenCV cannot write MJPG .avi files here"
    for k in range(round(seconds * FPS)):
        img = np.full((H, W, 3), 30, np.uint8)
        x = square_x(k / FPS)
        if x is not None:
            cx, cy = int(x * W), H // 2
            cv2.rectangle(img, (cx - 20, cy - 20), (cx + 20, cy + 20), COLOUR, -1)
        writer.write(img)
    writer.release()


class ColourDetector:
    """Stands in for MediaPipe: the orange square is a hand (its centre is the
    fingertip). Everything after the detector is the real pipeline."""

    def __init__(self, config):
        self.closed = False

    def detect(self, image, timestamp_ms):
        mask = cv2.inRange(image, (0, 150, 200), (60, 255, 255))
        ys, xs = np.nonzero(mask)
        if len(xs) < 50:
            return []
        h, w = image.shape[:2]
        pts = np.zeros((21, 3), np.float32)
        pts[:, 0] = np.linspace(xs.min(), xs.max(), 21) / w
        pts[:, 1] = np.linspace(ys.min(), ys.max(), 21) / h
        pts[8, :2] = xs.mean() / w, ys.mean() / h     # index fingertip at the centre
        return [Hand(pts, "Right", 0.9)]

    def close(self):
        self.closed = True


def write_config(tmp_path):
    path = tmp_path / "config.yaml"
    model = (ROOT / "models" / "hand_landmarker.task").as_posix()
    path.write_text(f"source: 0\nmax_hands: 2\nwidth: 640\nheight: 480\nfps: 30\nport: 8765\n"
                    f"hold_seconds: 1.0\nhold_radius: 0.03\n"
                    f"model_path: {model}\npreview: false\n", encoding="utf-8")
    return path


LABELS = """scenario: S4
segments:
  - {start_s: 0.0, end_s: 1.0, expected_hands: 0}
  - {start_s: 1.0, end_s: 2.0, expected_hands: 1, side: left}
  - {start_s: 2.0, end_s: 3.5, expected_hands: 1, still: true, note: "target"}
  - {start_s: 3.5, end_s: 4.5, expected_hands: 0}
events:
  - {time_s: 3.0, name: select}
"""


@pytest.fixture
def recordings(tmp_path):
    folder = tmp_path / "recordings"
    folder.mkdir()
    write_video(folder / "s4_square.avi")
    (folder / "s4_square.labels.yaml").write_text(LABELS, encoding="utf-8")
    write_video(folder / "unlabelled.avi", seconds=1)
    write_video(folder / "badlabels.avi", seconds=1)
    (folder / "badlabels.labels.yaml").write_text("segments: [{start_s: 0}]\n",
                                                  encoding="utf-8")
    (folder / "broken.mp4").write_bytes(b"this is not a video")
    (folder / "notes.txt").write_text("not a video", encoding="utf-8")
    return folder


def evaluate_main(args, **kw):
    out = io.StringIO()
    code = evaluate.main([str(a) for a in args], out=out, **kw)
    return code, out.getvalue()


def test_evaluate_end_to_end_on_synthetic_video(tmp_path, recordings):
    out_dir = tmp_path / "report"
    code, log = evaluate_main(["--videos", recordings, "--config", write_config(tmp_path),
                               "--out", out_dir], make_detector=ColourDetector)
    assert code == 0, log
    assert "Evaluating 4 video(s), fast mode" in log         # notes.txt is not a video
    assert "broken.mp4" in log and "error:" in log
    assert "labels problem" in log
    data = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
    videos = {v["name"]: v for v in data["videos"]}
    assert set(videos) == {"s4_square.avi", "unlabelled.avi", "badlabels.avi", "broken.mp4"}

    m = videos["s4_square.avi"]
    assert m["labelled"] and m["frames"] == 135 and m["skipped_frames"] == 0
    assert m["detection_rate"] == 1.0 and m["detection_rate_all"] == 1.0
    assert m["id_changes"] == 0 and m["total_ids"] == 1
    assert len(m["events"]["matched"]) == 1, m["events"]
    assert m["events"]["missed"] == [] and m["events"]["extra"] == []
    assert abs(m["events"]["matched"][0]["offset_ms"]) <= 500
    still = m["segments"][2]
    assert still["still"] and still["jitter"]["1"]["std_px"] < 1.0      # json keys are text
    assert m["hand_size_px"]["median"] == pytest.approx(np.hypot(41, 41), abs=3)
    assert set(m["timing"]) == set(ev.STAGES) | {"processing"}
    assert m["timing"]["capture"]["mean"] > 0
    assert m["fps"] > 0 and m["mode"] == "fast"

    assert not videos["unlabelled.avi"]["labelled"] and videos["unlabelled.avi"]["fps"] > 0
    assert videos["badlabels.avi"]["labels_error"] and not videos["badlabels.avi"]["labelled"]
    assert "could not be opened" in videos["broken.mp4"]["error"]

    report = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "- matched select at 3.00 s" in report
    assert "| Select events matched | 1 of 1 matched (+-500 ms), 0 extra | PASS |" in report
    assert "| No ID changes while a hand stays in view | 0 ID changes | PASS |" in report
    assert "**Unlabelled**" in report and "**Labels file not used**" in report


def test_evaluate_realtime_single_file_and_overrides(tmp_path, recordings):
    out_dir = tmp_path / "report"
    seen = {}

    def make(config):
        seen["config"] = config
        return ColourDetector(config)

    code, log = evaluate_main(["--videos", recordings / "s4_square.avi", "--realtime",
                               "--config", write_config(tmp_path), "--out", out_dir,
                               "--max-hands", "8", "--roi", "0.1,0.1,0.8,0.8"],
                              make_detector=make)
    assert code == 0, log
    assert seen["config"].max_hands == 8 and tuple(seen["config"].roi) == (0.1, 0.1, 0.8, 0.8)
    m = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))["videos"][0]
    assert m["mode"] == "realtime" and m["max_hands"] == 8
    assert m["fps"] == pytest.approx(FPS, rel=0.15)       # paced by the video, not faster
    assert m["frames"] + m["skipped_frames"] >= 130
    assert len(m["events"]["matched"]) == 1


def test_evaluate_with_real_mediapipe(tmp_path, recordings):
    """The real detector on the synthetic video: it finds no hand in a square,
    and the report says so."""
    if not (ROOT / "models" / "hand_landmarker.task").is_file():
        pytest.skip("model file not present")
    out_dir = tmp_path / "report"
    code, log = evaluate_main(["--videos", recordings / "s4_square.avi", "--config",
                               write_config(tmp_path), "--out", out_dir])
    assert code == 0, log
    m = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))["videos"][0]
    assert m["frames"] == 135 and m["max_hands_seen"] == 0
    assert m["timing"]["detect"]["mean"] > 0
    assert m["detection_rate"] == 0.0
    assert len(m["events"]["missed"]) == 1


def test_evaluate_argument_and_input_errors(tmp_path, capsys):
    config = write_config(tmp_path)
    code, log = evaluate_main(["--videos", tmp_path / "nothing", "--config", config],
                              make_detector=ColourDetector)
    assert code == 1 and "No videos found" in log
    code, log = evaluate_main(["--videos", tmp_path, "--config", tmp_path / "missing.yaml"])
    assert code == 2 and "Config error" in log
    for bad in (["--roi", "0.5,0.5,0.8,0.8"], ["--roi", "1,2"], ["--max-hands", "9"]):
        with pytest.raises(SystemExit):
            evaluate.main(bad)
    capsys.readouterr()
    # only broken videos: a report is still written, exit code 1
    folder = tmp_path / "only_broken"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(b"x")
    code, log = evaluate_main(["--videos", folder, "--config", config, "--out",
                               tmp_path / "r"], make_detector=ColourDetector)
    assert code == 1 and (tmp_path / "r" / "report.md").is_file()


# --- record_video.py ----------------------------------------------------------------

class FakeWriter:
    def __init__(self, path, fourcc, fps, size):
        self.path, self.fps, self.size = path, fps, size
        self.frames = []
        self.released = False

    def isOpened(self):
        return True

    def write(self, image):
        self.frames.append(image)

    def release(self):
        self.released = True


def test_recorder_keeps_a_constant_frame_rate(tmp_path):
    rec = record_video.Recorder(30, make_writer=FakeWriter)
    rec.start(tmp_path / "r.mp4", (4, 4), now=100.0)
    writer = rec.writer
    # a camera at only 15 FPS for 2 s: every frame is written twice
    for k in range(30):
        rec.add(k, 100.0 + k / 15)
    summary = rec.stop()
    assert writer.released and not rec.recording
    assert summary["written"] == len(writer.frames) == 59
    assert summary["seconds"] == pytest.approx(59 / 30)
    assert summary["camera_fps"] == pytest.approx(15)
    assert summary["repeated"] == 29 and summary["dropped"] == 0
    assert writer.frames[:4] == [0, 0, 1, 1]
    assert "Camera delivered 15.0 FPS" in record_video.describe(summary)
    assert "slower than the config's fps" in record_video.describe(summary)


def test_recorder_drops_extra_frames(tmp_path):
    rec = record_video.Recorder(10, make_writer=FakeWriter)
    rec.start(tmp_path / "r.mp4", (4, 4), now=0.0)
    for k in range(40):                     # 40 FPS camera for 1 s into a 10 FPS file
        rec.add(k, k / 40)
    summary = rec.stop()
    assert summary["written"] == 10 and summary["dropped"] == 30
    assert "slower" not in record_video.describe(summary)
    assert rec.stop() is None


def test_recorder_output_path(tmp_path):
    import datetime
    when = datetime.datetime(2026, 12, 23, 10, 15, 0)
    assert record_video.output_path(tmp_path, "s1 one/hand", when) == \
        tmp_path / "s1_one_hand_20261223-101500.mp4"


def test_recorder_writes_a_real_file(tmp_path):
    rec = record_video.Recorder(FPS)
    path = tmp_path / "sub" / "clip.mp4"
    rec.start(path, (W, H), now=0.0)
    for k in range(15):
        rec.add(np.full((H, W, 3), k * 10, np.uint8), k / FPS)
    rec.stop()
    cap = cv2.VideoCapture(str(path))
    assert cap.isOpened() and cap.get(cv2.CAP_PROP_FPS) == pytest.approx(FPS)
    assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 15
    cap.release()


def test_record_video_refuses_a_video_file_source(tmp_path, capsys):
    config = write_config(tmp_path)
    assert record_video.main(["--config", str(config), "--source", "clip.mp4"]) == 2
    assert "record from a camera" in capsys.readouterr().err


# --- delay_counter.py ----------------------------------------------------------------

def test_delay_counter_image_changes_with_time():
    a = delay_counter.render_counter(1234, (450, 180))
    b = delay_counter.render_counter(1250, (450, 180), fps=60)
    assert a.shape == (180, 450, 3) and a.dtype == np.uint8
    assert a.any() and not np.array_equal(a, b)
    # the bar moves across once a second
    bar_row = a[-10]
    assert np.flatnonzero(bar_row.max(axis=1))[0] == int(0.234 * 450)
