"""Draw the table area (roi) on a camera or video frame and print it for config.yaml.

    python scripts\\roi_picker.py                       source from config.yaml
    python scripts\\roi_picker.py --source 1            another webcam
    python scripts\\roi_picker.py --source recordings\\top_view.mp4 --at 5
    python scripts\\roi_picker.py --source rtsp://user:password@192.168.1.20:554/stream1

Shows one frame (from a video: the one --at seconds in). Drag a rectangle
around the table, press Enter or Space to accept (c cancels), and the line to
paste into config.yaml is printed, for example:

    roi: {x: 0.105, y: 0.062, w: 0.79, h: 0.875}

Draw it a little larger than the play area, so a fingertip at the edge of the
table is still inside. The current roi from the config is drawn in orange.
"""

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from capture import CaptureError, VideoSource  # noqa: E402
from config import (ConfigError, MIN_ROI_PIXELS, Roi, load_config,  # noqa: E402
                    redact_source, roi_size_warning, source_kind)
from debug_view import draw_roi, put_text  # noqa: E402

WINDOW = "Draw the table area, Enter to accept, c to cancel"
MAX_WINDOW = (1600, 900)        # large frames are shown smaller (the result is in 0-1 anyway)


def rect_to_roi(rect, frame_width, frame_height, digits=3):
    """cv2.selectROI's (x, y, w, h) in pixels -> Roi in 0-1, rounded to `digits`.

    Rounded outwards (left/top down, right/bottom up) so the area never gets
    smaller, and kept inside the frame (x + w <= 1, y + h <= 1).
    """
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        raise ValueError("empty rectangle")
    scale = 10 ** digits
    left = math.floor(x / frame_width * scale) / scale
    top = math.floor(y / frame_height * scale) / scale
    right = min(math.ceil((x + w) / frame_width * scale) / scale, 1.0)
    bottom = min(math.ceil((y + h) / frame_height * scale) / scale, 1.0)
    return Roi(max(left, 0.0), max(top, 0.0),
               round(right - max(left, 0.0), digits), round(bottom - max(top, 0.0), digits))


def roi_yaml(roi):
    """The config.yaml line for this roi."""
    return f"roi: {{x: {roi.x:g}, y: {roi.y:g}, w: {roi.w:g}, h: {roi.h:g}}}"


def grab_frame(source, at_seconds, config):
    """One BGR image from the source: for a video file the one at_seconds in."""
    video = VideoSource(source, width=config.width, height=config.height, fps=config.fps,
                        video_mode="every_frame",
                        reconnect_initial_ms=config.reconnect_initial_ms,
                        reconnect_max_ms=config.reconnect_max_ms)
    with video:
        if video.kind == "file":
            skip = int(at_seconds * (video.video_fps or 30))
            frame = None
            for _ in range(skip + 1):
                frame = video.read() or frame
            return frame.image if frame else None
        # Camera or stream: give it a moment (auto exposure), then take the newest frame.
        image = None
        for _ in range(15):
            frame = video.read()
            if frame.image is not None:
                image = frame.image
        if image is None:
            raise CaptureError(f"{redact_source(source)} sent no image.")
        return image


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pick the table area (roi) for config.yaml")
    parser.add_argument("--config", default=ROOT / "config.yaml", type=Path)
    parser.add_argument("--source", help="webcam index, video file or URL "
                                         "(default: source from the config)")
    parser.add_argument("--at", type=float, default=0.0, metavar="SECONDS",
                        help="video file: take the frame this many seconds in (default 0)")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2
    source = config.source
    if args.source is not None:
        source = int(args.source) if args.source.isdigit() else args.source
    if source_kind(source) == "file":
        source = str(Path(source).resolve())

    try:
        image = grab_frame(source, args.at, config)
    except CaptureError as e:
        print(f"Capture error: {e}", file=sys.stderr)
        return 1
    if image is None:
        print("No frame could be read.", file=sys.stderr)
        return 1
    height, width = image.shape[:2]

    # Show it no larger than the screen; selectROI works in the shown pixels.
    scale = min(1.0, MAX_WINDOW[0] / width, MAX_WINDOW[1] / height)
    shown = cv2.resize(image, (round(width * scale), round(height * scale))) if scale < 1 else image.copy()
    draw_roi(shown, config.roi)
    put_text(shown, "Drag around the table, Enter: accept, c: cancel", (10, 30), (0, 255, 255), 0.7)
    rect = cv2.selectROI(WINDOW, shown, showCrosshair=True, fromCenter=False)
    cv2.destroyAllWindows()
    if rect[2] <= 0 or rect[3] <= 0:
        print("Cancelled; nothing changed.")
        return 1
    rect = tuple(v / scale for v in rect)
    roi = rect_to_roi(rect, width, height)

    _, _, pw, ph = roi.pixel_rect(width, height)
    print(f"Frame {width}x{height}; table area {pw}x{ph} pixels.")
    warning = roi_size_warning(roi, width, height)
    if warning:
        print(f"Warning: {warning}")
    elif min(pw, ph) < 2 * MIN_ROI_PIXELS:
        print("Note: a small area; hands will be small. A higher resolution helps.")
    print("\nPaste this into config.yaml (replace the old roi line):\n")
    print(roi_yaml(roi))
    return 0


if __name__ == "__main__":
    sys.exit(main())
