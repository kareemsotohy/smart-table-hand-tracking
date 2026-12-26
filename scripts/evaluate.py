"""Run the hand tracking pipeline on recorded videos and write an evaluation report.

    python scripts/evaluate.py                          # every video in recordings/
    python scripts/evaluate.py --videos recordings/s3_eight_hands.mp4 --realtime
    python scripts/evaluate.py --roi 0.15,0.1,0.7,0.8 --max-hands 8

Each video may have a labels file next to it, <name>.labels.yaml (format in
recordings/README.md). The report goes to recordings/reports/<timestamp>/
(report.md and metrics.json), which git ignores.

Default mode: every frame of the video, as fast as possible (the FPS says how
fast the computer is). --realtime: frames at the video's own speed, late frames
skipped, like a live camera (the FPS then cannot be higher than the video's).
Timestamps are always video time, so holding still selects after hold_seconds
of video either way.

The real detector, tracker, smoothing, mapping and actions run; only the
WebSocket publisher is replaced by an in-memory collector.
"""

import argparse
import dataclasses
import datetime
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import ConfigError, MAX_HANDS_LIMIT, Roi, load_config  # noqa: E402
from evaluation import (DEFAULT_MARGIN_S, VIDEO_SUFFIXES, LabelsError,  # noqa: E402
                        default_out_dir, labels_path_for, load_labels, run_video,
                        video_metrics, write_report)


def parse_roi(text):
    try:
        x, y, w, h = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected x,y,w,h, e.g. 0.15,0.1,0.7,0.8") from None
    if not (x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= 1 + 1e-9 and y + h <= 1 + 1e-9):
        raise argparse.ArgumentTypeError("roi must lie inside 0-1 with w, h > 0")
    return Roi(x, y, w, h)


def parse_max_hands(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a whole number") from None
    if not 1 <= n <= MAX_HANDS_LIMIT:
        raise argparse.ArgumentTypeError(f"must be 1-{MAX_HANDS_LIMIT}")
    return n


def find_videos(path):
    """Video files in a folder (not its reports/ subfolder), or the one file given."""
    path = Path(path)
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    return sorted(p for p in path.iterdir()
                  if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES)


def main(argv=None, *, make_detector=None, out=sys.stdout):
    parser = argparse.ArgumentParser(description="Evaluate hand tracking on recorded videos")
    parser.add_argument("--videos", type=Path, default=ROOT / "recordings",
                        help="a video file or a folder of videos (default recordings/)")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--out", type=Path, default=None,
                        help="report folder (default recordings/reports/<timestamp>/)")
    parser.add_argument("--max-hands", type=parse_max_hands, default=None,
                        help="overrides max_hands from the config")
    parser.add_argument("--roi", type=parse_roi, default=None,
                        help="table area x,y,w,h in 0-1, overrides roi from the config")
    parser.add_argument("--realtime", action="store_true",
                        help="feed frames at the video's real speed, skipping late ones")
    parser.add_argument("--margin", type=float, default=DEFAULT_MARGIN_S,
                        help="seconds left out at each end of a labelled segment "
                             f"(default {DEFAULT_MARGIN_S})")
    args = parser.parse_args(argv)

    def say(text=""):
        print(text, file=out, flush=True)

    try:
        config = load_config(args.config)
    except ConfigError as e:
        say(f"Config error: {e}")
        return 2
    changes = {}
    if args.max_hands is not None:
        changes["max_hands"] = args.max_hands
    if args.roi is not None:
        changes["roi"] = args.roi
    config = dataclasses.replace(config, **changes)
    if make_detector is None and not config.model_path.is_file():
        say(f"Model file not found: {config.model_path}")
        return 2

    videos = find_videos(args.videos)
    if not videos:
        say(f"No videos found in {args.videos} ({', '.join(VIDEO_SUFFIXES)}). "
            "Record some first: docs/test-protocol.md.")
        return 1

    mode = "realtime" if args.realtime else "fast"
    say(f"Evaluating {len(videos)} video(s), {mode} mode, max_hands {config.max_hands}, "
        f"roi {tuple(config.roi)}")
    metrics = []
    for video in videos:
        labels, labels_error = None, None
        labels_file = labels_path_for(video)
        if labels_file.is_file():
            try:
                labels = load_labels(labels_file)
            except LabelsError as e:
                labels_error = str(e)
                say(f"  labels problem, evaluating {video.name} as unlabelled:\n{e}")
        say(f"- {video.name} ({'labelled' if labels else 'unlabelled'}) ...")
        run = run_video(video, config, labels=labels, labels_error=labels_error,
                        realtime=args.realtime, make_detector=make_detector)
        m = video_metrics(run, margin_s=args.margin)
        metrics.append(m)
        if run.error:
            say(f"  error: {run.error}")
        if m.get("fps") is not None:
            rate = m.get("detection_rate")
            say(f"  {m['frames']} frames, {m['fps']:.1f} FPS, processing p95 "
                f"{m['timing']['processing']['p95']:.0f} ms"
                + (f", detection {100 * rate:.1f} %" if rate is not None else ""))

    settings = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "mode": mode,
                "max_hands": config.max_hands, "roi": tuple(config.roi),
                "config": str(args.config), "videos": str(args.videos),
                "margin_s": args.margin}
    out_dir = args.out or default_out_dir(ROOT)
    report = write_report(out_dir, metrics, settings)
    say(f"Report: {report}")
    say(f"Metrics: {report.with_name('metrics.json')}")
    return 0 if any(m.get("fps") is not None for m in metrics) else 1


if __name__ == "__main__":
    sys.exit(main())
