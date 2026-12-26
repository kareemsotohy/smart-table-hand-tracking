"""How fast is the hand tracking with 2, 4 or 8 hands, with and without the table area?

    python scripts\\benchmark_hands.py                         source from config.yaml, 10 s each
    python scripts\\benchmark_hands.py --source recordings\\top_view.mp4 --seconds 20
    python scripts\\benchmark_hands.py --roi 0.15,0.1,0.7,0.8 --hands 4,8
    python scripts\\benchmark_hands.py --mosaic 2x2              rough stress test, see below

Runs the real detector, tracker, smoothing, mapping and actions (no WebSocket)
on the source for --seconds per setting: max_hands 2, 4 and 8, each on the
full frame and on the table area (roi). Prints frames per second and the
average milliseconds per stage.

Reading the numbers:
- With a camera, FPS cannot exceed the camera's own frame rate; "detect ms"
  is the number to compare. A video file is read as fast as possible.
- MediaPipe's cost grows with the hands it actually sees, not with max_hands.
  With no hands in view every setting costs about the same: put hands in view
  (or use a recording with hands) to measure 4 or 8 hands.
- --mosaic 2x2 shows the frame 4 times, each a quarter size, to get more (and
  smaller) hands into one image. This is a ROUGH STRESS TEST ONLY: copies of
  the same hands, tiled, are not 4 children at a real table. It is not proof
  that the real table works.
"""

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from actions import ActionDetector  # noqa: E402
from capture import CaptureError, Frame, VideoSource  # noqa: E402
from config import FULL_FRAME, ConfigError, Roi, load_config, redact_source  # noqa: E402
from detector import DetectorError, HandDetector  # noqa: E402
from pipeline import Pipeline  # noqa: E402
from smoothing import HandSmoother  # noqa: E402
from tracker import HandTracker  # noqa: E402

STAGES = ("detect", "track", "smooth", "map", "actions")
WARMUP_FRAMES = 10              # the first frames include model start-up; not counted
EXAMPLE_ROI = Roi(0.15, 0.1, 0.7, 0.8)


def mosaic(image, cols, rows):
    """The image tiled cols x rows, each tile shrunk so the result keeps the size."""
    height, width = image.shape[:2]
    tile = cv2.resize(image, (width // cols, height // rows), interpolation=cv2.INTER_AREA)
    grid = np.vstack([np.hstack([tile] * cols)] * rows)
    if grid.shape[:2] != (height, width):
        grid = cv2.resize(grid, (width, height))
    return grid


class BenchSource:
    """Frames from a source, optionally tiled; a video file starts again when it ends.
    Timestamps keep increasing across the restart (MediaPipe needs that)."""

    def __init__(self, make_video, tiles=None):
        self.make_video, self.tiles = make_video, tiles
        self.video = make_video().open()
        self.offset = 0
        self.last_ts = -1
        self.index = 0

    def read(self):
        frame = self.video.read()
        if frame is None:                    # video file ended: play it again
            self.video.close()
            self.video = self.make_video().open()
            self.offset = self.last_ts + 33
            frame = self.video.read()
            if frame is None:
                return None
        if frame.image is None:              # network stream down
            return frame
        image = mosaic(frame.image, *self.tiles) if self.tiles else frame.image
        ts = max(frame.timestamp_ms + self.offset, self.last_ts + 1)
        self.last_ts = ts
        self.index += 1
        return Frame(image, ts, self.index)

    def close(self):
        self.video.close()


def run_setting(source, config, max_hands, roi, seconds):
    """One measurement: (frames, fps, {stage: avg ms}, average hands, most hands)."""
    with HandDetector(config.model_path, max_hands, roi=roi) as detector:
        pipeline = Pipeline(source, detector, HandTracker(), HandSmoother.from_config(config),
                            ActionDetector.from_config(config), publisher=None)
        results = []
        n = 0
        start = None
        while True:
            result = pipeline.step()
            if result is None:
                break
            n += 1
            if n == WARMUP_FRAMES:
                start = time.perf_counter()
            if n <= WARMUP_FRAMES or not result.connected:
                continue
            results.append(result)
            if time.perf_counter() - start >= seconds:
                break
    elapsed = time.perf_counter() - start if start else 0
    if not results:
        return 0, 0.0, {s: 0.0 for s in STAGES}, 0.0, 0
    stage = {s: sum(r.stage_ms[s] for r in results) / len(results) for s in STAGES}
    hands = [len(r.hands) for r in results]
    return (len(results), len(results) / elapsed if elapsed else 0.0, stage,
            sum(hands) / len(hands), max(hands))


def parse_roi(text):
    try:
        x, y, w, h = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected x,y,w,h, e.g. 0.15,0.1,0.7,0.8") from None
    if not (x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= 1 + 1e-9 and y + h <= 1 + 1e-9):
        raise argparse.ArgumentTypeError("roi must lie inside 0-1 with w, h > 0")
    return Roi(x, y, w, h)


def parse_mosaic(text):
    try:
        cols, rows = (int(v) for v in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("expected COLSxROWS, e.g. 2x2") from None
    if not (1 <= cols <= 4 and 1 <= rows <= 4):
        raise argparse.ArgumentTypeError("1x1 to 4x4")
    return cols, rows


def main(argv=None):
    parser = argparse.ArgumentParser(description="Benchmark hand tracking with 2/4/8 hands")
    parser.add_argument("--config", default=ROOT / "config.yaml", type=Path)
    parser.add_argument("--source", help="webcam index, video file or URL (default: config)")
    parser.add_argument("--seconds", type=float, default=10.0, help="per setting (default 10)")
    parser.add_argument("--hands", default="2,4,8", help="max_hands values (default 2,4,8)")
    parser.add_argument("--roi", type=parse_roi, metavar="X,Y,W,H",
                        help="table area to compare with the full frame (default: the "
                             "config's roi, or an example 0.15,0.1,0.7,0.8 if that is full)")
    parser.add_argument("--mosaic", type=parse_mosaic, metavar="COLSxROWS",
                        help="tile the frame, e.g. 2x2: a rough stress test only")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        hands_list = [int(v) for v in args.hands.split(",")]
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2
    except ValueError:
        parser.error("--hands: e.g. 2,4,8")
    if any(not 1 <= h <= 8 for h in hands_list):
        parser.error("--hands: each from 1 to 8")

    source = config.source
    if args.source is not None:
        source = int(args.source) if args.source.isdigit() else args.source
    roi = args.roi or (config.roi if not config.roi.is_full else EXAMPLE_ROI)
    roi_note = ("from --roi" if args.roi else "from config.yaml" if not config.roi.is_full
                else "an example; set yours with scripts/roi_picker.py")

    def make_video():
        return VideoSource(source, width=config.width, height=config.height, fps=config.fps,
                           video_mode="every_frame",
                           reconnect_initial_ms=config.reconnect_initial_ms,
                           reconnect_max_ms=config.reconnect_max_ms)

    try:
        bench = BenchSource(make_video, args.mosaic)
    except CaptureError as e:
        print(f"Capture error: {e}", file=sys.stderr)
        return 1
    size = bench.video.frame_size
    print(f"Source: {bench.video.description}, {size[0]}x{size[1]}" if size else
          f"Source: {bench.video.description}")
    print(f"Table area: x={roi.x:g} y={roi.y:g} w={roi.w:g} h={roi.h:g} ({roi_note})")
    if args.mosaic:
        print(f"MOSAIC {args.mosaic[0]}x{args.mosaic[1]}: every frame is tiled. ROUGH STRESS "
              "TEST ONLY: tiled copies of the same hands, not proof that the real table works.")
    print(f"{args.seconds:g} s per setting after {WARMUP_FRAMES} warm-up frames; no WebSocket.\n")

    header = (f"{'area':<6} {'max_hands':>9} {'frames':>7} {'FPS':>6}  "
              + "  ".join(f"{s:>7}" for s in STAGES) + f"  {'total':>7}  {'hands avg/max':>13}")
    print(header)
    print("-" * len(header))
    rows = []
    try:
        for area, r in (("full", FULL_FRAME), ("roi", roi)):
            for max_hands in hands_list:
                frames, fps, stage, avg, most = run_setting(bench, config, max_hands, r,
                                                            args.seconds)
                total = sum(stage.values())
                rows.append((area, max_hands, frames, fps, stage, total, avg, most))
                print(f"{area:<6} {max_hands:>9} {frames:>7} {fps:>6.1f}  "
                      + "  ".join(f"{stage[s]:>7.1f}" for s in STAGES)
                      + f"  {total:>7.1f}  {avg:>8.1f}/{most:<4}", flush=True)
    except DetectorError as e:
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped (Ctrl+C).")
    finally:
        bench.close()
    print("\nms = average per frame. With a camera, FPS is capped by the camera's frame rate.")
    if rows and max(r[7] for r in rows) == 0:
        print("No hands were seen: the times are for an empty view. Put hands in view to "
              "measure the cost per hand.")
    if args.mosaic:
        print("Reminder: --mosaic is a rough stress test only, not proof that the real "
              "table works.")
    print(f"Source shown as: {redact_source(source)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
