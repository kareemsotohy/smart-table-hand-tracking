"""Tune the fingertip smoothing live on the camera (or a video file).

    python scripts\\tune_smoothing.py                  settings from config.yaml
    python scripts\\tune_smoothing.py --config other.yaml

Runs capture, detector and tracker like main.py and shows each hand's index
fingertip twice: raw in red, smoothed in green, each with a short trail.
The two sliders change min_cutoff and beta while it runs:

- Hold a finger still: the green point should stand still while the red one
  shakes. If green shakes too, lower min_cutoff.
- Move the finger fast: green should stay on red. If it trails behind, raise beta.
The "spread" next to each hand is how much its last 20 points scatter: with
the finger held still, that is the jitter in pixels.

Keys: s prints the current values as lines for config.yaml, q quits (closing
the window also quits). smoothing_d_cutoff and smoothing_reset_ms are taken
from the config. Smoothing is always on here, whatever smoothing_enabled says.
"""

import argparse
import os
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from capture import CaptureError, VideoSource  # noqa: E402
from config import ConfigError, load_config  # noqa: E402
from debug_view import put_text  # noqa: E402
from detector import DetectorError, HandDetector  # noqa: E402
from smoothing import HandSmoother  # noqa: E402
from tracker import HandTracker  # noqa: E402

WINDOW = "Tune smoothing: red raw, green smoothed (s print, q quit)"
RAW_COLOR = (0, 0, 255)         # BGR red
SMOOTH_COLOR = (0, 220, 0)      # BGR green
TRAIL_FRAMES = 20

# Sliders are whole numbers: min_cutoff in 0.01 Hz steps, beta in 0.1 steps.
# The real values are shown in the image. (OpenCV cuts long slider names short.)
MIN_CUTOFF_BAR, MIN_CUTOFF_SCALE, MIN_CUTOFF_MAX = "mincut%", 100, 500  # 0.01 .. 5 Hz
BETA_BAR, BETA_SCALE, BETA_MAX = "beta x10", 10, 1000                   # 0 .. 100


def slider_values():
    min_cutoff = max(1, cv2.getTrackbarPos(MIN_CUTOFF_BAR, WINDOW)) / MIN_CUTOFF_SCALE
    beta = cv2.getTrackbarPos(BETA_BAR, WINDOW) / BETA_SCALE
    return min_cutoff, beta


def config_lines(min_cutoff, beta):
    return f"smoothing_min_cutoff: {float(min_cutoff)}\nsmoothing_beta: {float(beta)}"


def jitter_px(points):
    """Average distance from the mean of the points, in pixels.
    Means jitter only while the finger is held still."""
    if len(points) < 2:
        return 0.0
    mx = sum(p[0] for p in points) / len(points)
    my = sum(p[1] for p in points) / len(points)
    return sum(((p[0] - mx) ** 2 + (p[1] - my) ** 2) ** 0.5 for p in points) / len(points)


def draw(image, trails, hand_id, raw, smooth):
    h, w = image.shape[:2]
    raw_px = (int(raw[0] * w), int(raw[1] * h))
    smooth_px = (int(smooth[0] * w), int(smooth[1] * h))
    trail_raw, trail_smooth = trails.setdefault(
        hand_id, (deque(maxlen=TRAIL_FRAMES), deque(maxlen=TRAIL_FRAMES)))
    trail_raw.append(raw_px)
    trail_smooth.append(smooth_px)
    for trail, color in ((trail_raw, RAW_COLOR), (trail_smooth, SMOOTH_COLOR)):
        for a, b in zip(trail, list(trail)[1:]):
            cv2.line(image, a, b, color, 1, cv2.LINE_AA)
    cv2.circle(image, raw_px, 6, RAW_COLOR, -1, cv2.LINE_AA)
    cv2.circle(image, smooth_px, 9, SMOOTH_COLOR, 2, cv2.LINE_AA)
    put_text(image, f"#{hand_id} spread raw {jitter_px(trail_raw):.1f} px, "
                    f"smoothed {jitter_px(trail_smooth):.1f} px",
             (smooth_px[0] + 14, smooth_px[1] - 12), SMOOTH_COLOR, 0.5)


def run(video, detector, tracker, smoother):
    cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
    cv2.createTrackbar(MIN_CUTOFF_BAR, WINDOW,
                       round(smoother.min_cutoff * MIN_CUTOFF_SCALE), MIN_CUTOFF_MAX, lambda v: None)
    cv2.createTrackbar(BETA_BAR, WINDOW,
                       round(smoother.beta * BETA_SCALE), BETA_MAX, lambda v: None)
    trails = {}
    try:
        while True:
            frame = video.read()
            if frame is None:
                print("End of video.")
                break
            min_cutoff, beta = slider_values()
            if (min_cutoff, beta) != (smoother.min_cutoff, smoother.beta):
                smoother.set_parameters(min_cutoff=min_cutoff, beta=beta)

            height, width = frame.image.shape[:2]
            hands = detector.detect(frame.image, frame.timestamp_ms)
            tracked = tracker.update(hands, frame.timestamp_ms, aspect=width / height)
            smoothed = smoother.update(frame.timestamp_ms, tracked)

            image = frame.image.copy()
            for raw, smooth in zip(tracked, smoothed):
                draw(image, trails, raw.id, raw.hand.index_tip, smooth.hand.index_tip)
            for gone in set(trails) - {t.id for t in tracked}:
                del trails[gone]
            put_text(image, f"min_cutoff {min_cutoff:g}   beta {beta:g}   "
                            f"d_cutoff {smoother.d_cutoff:g}", (10, 28))
            cv2.imshow(WINDOW, image)

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("s"), ord("S")):
                print("\n# paste into config.yaml")
                print(config_lines(min_cutoff, beta), flush=True)
            elif key in (ord("q"), ord("Q")):
                break
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        cv2.destroyAllWindows()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tune the fingertip smoothing live")
    parser.add_argument("--config", default=ROOT / "config.yaml", type=Path,
                        help="path to the YAML config file (default: config.yaml)")
    args = parser.parse_args(argv)

    if "OPENCV_LOG_LEVEL" not in os.environ:
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)

    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2
    if not config.model_path.is_file():
        print(f"Model file not found: {config.model_path}", file=sys.stderr)
        return 1

    smoother = HandSmoother(config.smoothing_min_cutoff, config.smoothing_beta,
                            config.smoothing_d_cutoff, config.smoothing_reset_ms)
    print("Starting values from the config:")
    print(config_lines(smoother.min_cutoff, smoother.beta))

    try:
        detector = HandDetector(config.model_path, config.max_hands)
    except DetectorError as e:
        print(e, file=sys.stderr)
        return 1
    video = VideoSource.from_config(config)
    try:
        video.open()
        print(f"Opened {video.description}. Press s to print values, q to quit.")
        run(video, detector, HandTracker(), smoother)
    except CaptureError as e:
        print(f"Capture error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped (Ctrl+C).")
        return 130
    finally:
        video.close()
        detector.close()
    print("Last values:")
    print(config_lines(smoother.min_cutoff, smoother.beta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
