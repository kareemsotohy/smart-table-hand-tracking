"""Runs the hand tracking service.

    python main.py                       camera or video from config.yaml, games on ws://
    python main.py --no-preview          no window (for example on a table computer)
    python main.py --no-publish          no WebSocket server (measure speed without a game)
    python main.py --stats-interval 2    print timing stats every 2 s (0 = off)

Pipeline per frame (pipeline.py): capture -> detector -> tracker -> smoothing
-> mapping -> actions -> publisher. Quit with q or by closing the preview
window, or Ctrl+C. A video file ends the program when it ends.
"""

import argparse
import os
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import cv2

from actions import ActionDetector
from capture import CaptureError, VideoSource
from config import ConfigError, check_timing, load_config, redact_source
from debug_view import FpsMeter, blank_image, draw_pipeline
from detector import DetectorError, HandDetector
from pipeline import Pipeline, Stats, TimingCheck
from publisher import Publisher, PublisherError
from smoothing import HandSmoother
from tracker import HandTracker

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.yaml"
WINDOW = "Smart Table preview (q to quit)"
EVENT_SHOWN_MS = 1000       # how long the preview shows the last event
TIMING_CHECK_FRAMES = 30


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Smart Table hand tracking service")
    parser.add_argument("--config", default=DEFAULT_CONFIG, type=Path,
                        help="path to the YAML config file (default: config.yaml next to main.py)")
    parser.add_argument("--camera", type=int, help="override the configured source with a camera index")
    parser.add_argument("--desk", action="store_true",
                        help="two hands, 700 ms hold, 200 ms before the progress ring")
    parser.add_argument("--no-preview", action="store_true",
                        help="no preview window (overrides 'preview' in the config)")
    parser.add_argument("--no-publish", action="store_true",
                        help="no WebSocket server: run and measure without a game")
    parser.add_argument("--stats-interval", type=float, metavar="SECONDS",
                        help="print stats this often, 0 = off (overrides stats_interval_seconds)")
    args = parser.parse_args(argv)
    if args.stats_interval is not None and not args.stats_interval >= 0:
        parser.error("--stats-interval must be 0 or more")
    return args


def run(pipeline, *, preview, stats, timing, roi=None, out=sys.stdout, err=sys.stderr):
    """Process frames until the video ends, q, or the window is closed.
    roi: the table area, drawn in the preview. Returns the reason it stopped.
    """
    meter = FpsMeter()
    last_event = None           # (Event, timestamp_ms when it happened)
    if preview:
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
    while True:
        result = pipeline.step()
        if result is None:
            pipeline.finish()
            return "end of video"
        ts = result.frame.timestamp_ms
        fps = meter.tick(time.perf_counter())
        clients = pipeline.client_count if pipeline.publisher is not None else None

        for e in result.events:
            print(f"event  t={ts:>7} ms  {e.name:<11} hand #{e.hand_id} "
                  f"at ({e.x:.2f}, {e.y:.2f})", file=out, flush=True)
            last_event = (e, ts)
        text = stats.add(result, clients)
        if text:
            print(text, file=out, flush=True)
        warnings = timing.add(ts, result.connected)
        for w in warnings or []:
            print(f"Warning: {w}", file=err, flush=True)

        if preview:
            shown = last_event[0] if last_event and ts - last_event[1] <= EVENT_SHOWN_MS else None
            if result.frame.image is not None:
                image = result.frame.image.copy()
            else:                       # network camera down: no image to show
                image = blank_image(getattr(pipeline.source, "frame_size", None))
            image = draw_pipeline(image, result, fps, clients, shown, roi)
            cv2.imshow(WINDOW, image)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), ord("Q")):
                return "q pressed"
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                return "window closed"


def main(argv=None, *, make_source=None, make_detector=None, out=sys.stdout, err=sys.stderr):
    """make_source(config), make_detector(config): replacements for tests."""
    args = parse_args(argv)

    # OpenCV logs its own warnings while it probes camera backends (also during
    # reconnect attempts); our messages say what went wrong instead. To see them
    # when debugging, set OPENCV_LOG_LEVEL in the shell, e.g. OPENCV_LOG_LEVEL=INFO.
    if "OPENCV_LOG_LEVEL" not in os.environ:
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)

    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=err)
        return 2
    if args.camera is not None:
        if args.camera < 0:
            print("Camera index must be nonnegative", file=err)
            return 2
        config = replace(config, source=args.camera)
    if args.desk:
        config = replace(config, max_hands=2, actions_enabled=True,
                         hold_seconds=0.7, hold_start_ms=200)
    if args.stats_interval is not None:
        config = replace(config, stats_interval_seconds=args.stats_interval)
    if args.no_preview:
        config = replace(config, preview=False)

    if make_detector is None and not config.model_path.is_file():
        print(f"Model file not found: {config.model_path}", file=err)
        print("Set model_path in the config, or restore models/hand_landmarker.task "
              "from the repository.", file=err)
        return 1

    print(f"Config: {Path(args.config).resolve()}", file=out)
    for key, value in asdict(config).items():
        if key == "source":
            value = redact_source(value)        # no camera password on screen
        print(f"  {key:<24}{value}", file=out)

    try:
        detector = (make_detector(config) if make_detector
                    else HandDetector(config.model_path, config.max_hands, roi=config.roi))
    except DetectorError as e:
        print(e, file=err)
        return 1

    video = make_source(config) if make_source else VideoSource.from_config(config)
    publisher = None
    pipeline = None
    code = 0
    started = time.perf_counter()
    try:
        video.open()
        print(f"Opened {video.description}", file=out, flush=True)
        if not args.no_publish:
            publisher = Publisher(config.host, config.port)
            publisher.start()
            print(f"Games connect to ws://{config.host}:{publisher.port}", file=out)
        else:
            print("Not publishing (--no-publish).", file=out)

        pipeline = Pipeline(video, detector, HandTracker(), HandSmoother.from_config(config),
                            ActionDetector.from_config(config), publisher)
        timing = TimingCheck(lambda interval: check_timing(config, interval),
                             after_frames=TIMING_CHECK_FRAMES)
        started = time.perf_counter()
        reason = run(pipeline, preview=config.preview,
                     stats=Stats(config.stats_interval_seconds), timing=timing,
                     roi=config.roi, out=out, err=err)
        print(f"Stopped: {reason}.", file=out)
    except PublisherError as e:
        print(e, file=err)
        code = 1
    except CaptureError as e:
        print(f"Capture error: {e}", file=err)
        code = 1
    except KeyboardInterrupt:
        print("Stopped (Ctrl+C).", file=out)
        code = 130
    finally:
        if config.preview:
            cv2.destroyAllWindows()
        if publisher is not None:
            publisher.stop()
        video.close()
        detector.close()
    seconds = time.perf_counter() - started
    frames = pipeline.frames if pipeline is not None else 0
    if frames and seconds > 0:
        print(f"Processed {frames} frames in {seconds:.1f} s, average {frames / seconds:.1f} FPS",
              file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
