"""A fast millisecond counter window, for measuring the end-to-end delay by hand.

    python scripts/delay_counter.py            # q or Esc to quit, f for full screen

Point the table camera at this window (or at a second screen showing it), run
main.py with its preview next to it, and film both with a phone in slow
motion. In each video frame, the counter in this window minus the counter seen
inside the preview is the delay from the camera to the screen, through the
whole pipeline. Steps and how to read it: docs/test-protocol.md, "Measuring
the end-to-end delay".
"""

import argparse
import sys
import time

import cv2
import numpy as np

WINDOW = "Delay counter (q to quit, f full screen)"
WIDTH, HEIGHT = 900, 360
BAR_PERIOD_MS = 1000        # the bar runs across the window once a second


def render_counter(ms, size=(WIDTH, HEIGHT), fps=None):
    """The counter image for `ms` milliseconds: big digits and a moving bar.
    White on black, so the camera can read it even when it is out of focus."""
    width, height = size
    image = np.zeros((height, width, 3), np.uint8)
    text = f"{int(ms) % 100000:05d}"
    scale = width / 230
    thickness = max(int(scale * 2.5), 2)
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
    cv2.putText(image, text, ((width - tw) // 2, (height + th) // 2 - height // 10),
                cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), thickness, cv2.LINE_AA)
    # a bar that moves across once a second: shows a frozen screen at a glance
    x = int((ms % BAR_PERIOD_MS) / BAR_PERIOD_MS * width)
    cv2.rectangle(image, (x, height - height // 8), (min(x + width // 20, width), height - 4),
                  (255, 255, 255), -1)
    small = f"ms since start; window {fps:.0f} FPS" if fps else "ms since start"
    cv2.putText(image, small, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (160, 160, 160), 1,
                cv2.LINE_AA)
    return image


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fast on-screen counter for delay measurements")
    parser.add_argument("--width", type=int, default=WIDTH)
    parser.add_argument("--height", type=int, default=HEIGHT)
    args = parser.parse_args(argv)

    cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW, args.width, args.height)
    start = time.perf_counter()
    frames, fps, last = 0, None, start
    full = False
    while True:
        now = time.perf_counter()
        frames += 1
        if now - last >= 1.0:
            fps, frames, last = frames / (now - last), 0, now
        cv2.imshow(WINDOW, render_counter((now - start) * 1000, (args.width, args.height), fps))
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key == ord("f"):
            full = not full
            cv2.setWindowProperty(WINDOW, cv2.WND_PROP_FULLSCREEN,
                                  cv2.WINDOW_FULLSCREEN if full else cv2.WINDOW_NORMAL)
        if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            break
    cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    sys.exit(main())
