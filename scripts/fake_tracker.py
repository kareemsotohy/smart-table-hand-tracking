"""Sends fake hand data through the real Publisher, so a game can be built and
tested without a camera.

    python scripts\\fake_tracker.py              until Ctrl+C, 30 FPS
    python scripts\\fake_tracker.py --fps 60 --seconds 20

The scene repeats every 13 seconds, always with new hand IDs:
     0 - 11 s  hand A moves in a circle; a select event for it at 2, 6 and 10 s
     3 -  8 s  hand B appears, moves left to right, disappears
    11 - 13 s  no hands (frames with "hands": [])
    13 s       the next round starts with a new hand A
IDs are never reused. Host and port come from config.yaml.
"""

import argparse
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import ConfigError, load_config  # noqa: E402
from publisher import Publisher, PublisherError  # noqa: E402

ROUND_SECONDS = 13.0
CIRCLE_UNTIL = 11.0
SECOND_HAND = (3.0, 8.0)
SELECT_AT = (2.0, 6.0, 10.0)
STATUS_EVERY = 5.0


class FakeScene:
    """Fake hands as a function of time. Hands that appear get the next free ID."""

    def __init__(self):
        self.next_id = 1
        self.ids = {}           # role ("A", "B") -> current id
        self.last_t = -1.0

    def _id(self, role, visible, t, notes):
        if visible and role not in self.ids:
            self.ids[role] = self.next_id
            self.next_id += 1
            notes.append(f"t={t:6.2f} s  hand #{self.ids[role]} appears")
        elif not visible and role in self.ids:
            notes.append(f"t={t:6.2f} s  hand #{self.ids.pop(role)} disappears")
        return self.ids.get(role)

    def at(self, t):
        """Return (hands, events, notes) at t seconds since start.
        hands: (id, x, y, confidence); events: (id, x, y); notes: lines to print.
        """
        r = t % ROUND_SECONDS
        prev_r = self.last_t % ROUND_SECONDS if self.last_t >= 0 else -1.0
        hands, events, notes = [], [], []
        if self.last_t >= 0 and r < prev_r:   # a new round started
            self._id("A", False, t, notes)    # end the old round's hands; new ones get new IDs
            self._id("B", False, t, notes)
            prev_r = -1.0
        self.last_t = t

        a = self._id("A", r < CIRCLE_UNTIL, t, notes)
        if a is not None:
            angle = 2 * math.pi * r / 6.0                 # one turn every 6 s
            x, y = 0.5 + 0.25 * math.cos(angle), 0.5 + 0.3 * math.sin(angle)
            hands.append((a, x, y, 0.95))
            events += [(a, x, y) for s in SELECT_AT if prev_r < s <= r]

        b = self._id("B", SECOND_HAND[0] <= r < SECOND_HAND[1], t, notes)
        if b is not None:
            p = (r - SECOND_HAND[0]) / (SECOND_HAND[1] - SECOND_HAND[0])
            x, y = 0.1 + 0.8 * p, 0.2 + 0.05 * math.sin(6 * p)
            hands.append((b, x, y, 0.88))

        if not hands and prev_r < CIRCLE_UNTIL <= r:
            notes.append(f"t={t:6.2f} s  no hands for {ROUND_SECONDS - CIRCLE_UNTIL:g} s")
        return hands, events, notes


def run(publisher, fps, seconds, out, stats):
    """Publish until `seconds` have passed (None: forever). stats gets 'frames'
    and 'start', also when stopped by Ctrl+C."""
    scene = FakeScene()
    period = 1.0 / fps
    start = stats["start"] = time.perf_counter()
    next_at = start
    last_ms = -1
    frames = 0
    last_status, status_frames = start, 0
    while True:
        now = time.perf_counter()
        if seconds is not None and now - start >= seconds:
            break
        if now < next_at:
            time.sleep(next_at - now)
            now = time.perf_counter()
        # next frame time; if we fell behind, do not send a burst to catch up
        next_at = max(next_at + period, now)

        t = now - start
        timestamp_ms = max(int(t * 1000), last_ms + 1)
        last_ms = timestamp_ms
        hands, events, notes = scene.at(t)
        publisher.publish_frame(timestamp_ms, hands)
        for hand_id, x, y in events:
            publisher.publish_event("select", hand_id, x, y, timestamp_ms)
            notes.append(f"t={t:6.2f} s  select by hand #{hand_id} at ({x:.2f},{y:.2f})")
        frames += 1
        stats["frames"] = frames
        for line in notes:
            print(line, file=out)

        if now - last_status >= STATUS_EVERY:
            rate = (frames - status_frames) / (now - last_status)
            print(f"t={t:6.2f} s  {frames} frames sent, {rate:.1f} FPS over the last "
                  f"{now - last_status:.0f} s, {publisher.client_count} game(s) connected",
                  file=out)
            last_status, status_frames = now, frames
        out.flush()


def main(argv=None, out=None):
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="Send fake hand data to connected games")
    parser.add_argument("--fps", type=float, default=30.0, help="frames per second (default 30)")
    parser.add_argument("--seconds", type=float, help="stop after this many seconds "
                        "(default: run until Ctrl+C)")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml",
                        help="config file with host and port")
    args = parser.parse_args(argv)
    if not args.fps > 0:
        parser.error("--fps must be more than 0")

    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2

    publisher = Publisher(config.host, config.port)
    try:
        publisher.start()
    except PublisherError as e:
        print(e, file=sys.stderr)
        return 1

    print(f"Fake tracker on ws://{config.host}:{publisher.port} at {args.fps:g} FPS. "
          "Stop with Ctrl+C.", file=out)
    stats = {"frames": 0, "start": time.perf_counter()}
    try:
        run(publisher, args.fps, args.seconds, out, stats)
    except KeyboardInterrupt:
        print("Stopped (Ctrl+C).", file=out)
    finally:
        elapsed = time.perf_counter() - stats["start"]   # before stop(): closing takes time
        publisher.stop()
    print(f"Sent {stats['frames']} frames in {elapsed:.1f} s "
          f"({stats['frames'] / elapsed:.1f} FPS). Server stopped.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
