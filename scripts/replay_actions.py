"""Runs a built-in hand scenario through ActionDetector and prints a timeline.

    python scripts\\replay_actions.py              settings from config.yaml
    python scripts\\replay_actions.py --fps 15     a slower camera

No camera, no network: the finger paths are generated. The scenario (7 s):
    hand 1  moves (no events), holds still and selects, moves, starts a hold
            and leaves (cancel), holds through a 0.2 s loss and selects, then
            starts a hold and disappears for good (cancel after the grace time)
    hand 2  appears at 4 s, holds still and selects together with hand 1
"""

import argparse
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from actions import ActionDetector  # noqa: E402
from config import ConfigError, load_config  # noqa: E402

DURATION = 7.0
JITTER = 0.008          # how much a "still" finger shakes, in 0-1 coordinates


def lerp(a, b, f):
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


# Per hand: (from s, to s, what, start point, end point or None, note).
# "move" goes from start to end; "hold" stays at start with jitter; "gone" is not visible.
SCENARIO = {
    1: [
        (0.0, 1.0, "move", (0.10, 0.30), (0.40, 0.30), "moves across the table"),
        (1.0, 2.5, "hold", (0.40, 0.30), None, "stops and holds still for 1.5 s"),
        (2.5, 3.0, "move", (0.40, 0.30), (0.60, 0.50), "moves on"),
        (3.0, 3.5, "hold", (0.60, 0.50), None, "holds still for only 0.5 s"),
        (3.5, 4.0, "move", (0.60, 0.50), (0.70, 0.70), "moves away"),
        (4.0, 4.4, "hold", (0.70, 0.70), None, "holds still"),
        (4.4, 4.6, "gone", None, None, "is lost for 0.2 s (shorter than the grace time)"),
        (4.6, 5.3, "hold", (0.70, 0.70), None, "is back at the same spot, still holding"),
        (5.3, 5.5, "move", (0.70, 0.70), (0.20, 0.80), "moves away"),
        (5.5, 5.9, "hold", (0.20, 0.80), None, "holds still"),
        (5.9, DURATION, "gone", None, None, "disappears for good"),
    ],
    2: [
        (0.0, 4.0, "gone", None, None, None),
        (4.0, 5.5, "hold", (0.85, 0.20), None, "appears and holds still"),
        (5.5, DURATION, "gone", None, None, "leaves the table"),
    ],
}


def position(hand_id, t, rng):
    """(x, y) of the fingertip at t seconds, or None if not visible; and the segment."""
    for segment in SCENARIO[hand_id]:
        start, end, what, a, b, _ = segment
        if start <= t < end:
            if what == "gone":
                return None, segment
            if what == "move":
                return lerp(a, b, (t - start) / (end - start)), segment
            return (a[0] + rng.uniform(-JITTER, JITTER),
                    a[1] + rng.uniform(-JITTER, JITTER)), segment
    return None, None


def replay(detector, fps, out=sys.stdout):
    rng = random.Random(42)                 # same jitter on every run
    step_ms = 1000 / fps
    current = {}                            # hand id -> segment being played
    counts = {}
    n = 0
    while n * step_ms < DURATION * 1000:
        timestamp_ms = round(n * step_ms)
        t = timestamp_ms / 1000
        hands = []
        for hand_id in SCENARIO:
            p, segment = position(hand_id, t, rng)
            if segment is not current.get(hand_id):
                current[hand_id] = segment
                if segment and segment[5]:
                    print(f"{t:6.2f} s  hand {hand_id} {segment[5]}", file=out)
            if p is not None:
                hands.append((hand_id, *p))
        for e in detector.update(timestamp_ms, hands):
            counts[e.name] = counts.get(e.name, 0) + 1
            print(f"{e.timestamp_ms / 1000:6.2f} s      >> {e.name.upper():<11} hand {e.hand_id} "
                  f"at ({e.x:.3f}, {e.y:.3f})", file=out)
        n += 1
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay a generated scenario through hold-to-select")
    parser.add_argument("--fps", type=float, default=30.0, help="frames per second (default 30)")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    args = parser.parse_args(argv)
    if not args.fps > 0:
        parser.error("--fps must be more than 0")
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2

    detector = ActionDetector.from_config(config)
    print(f"Hold-to-select replay at {args.fps:g} FPS: hold_seconds {config.hold_seconds:g} s, "
          f"hold_radius {config.hold_radius:g}, hold_start_ms {config.hold_start_ms}, "
          f"hold_grace_ms {config.hold_grace_ms}, actions_enabled {config.actions_enabled}")
    print("  time    what happens  /  >> events from ActionDetector")
    counts = replay(detector, args.fps)
    summary = ", ".join(f"{counts.get(n, 0)} {n}" for n in ("hold_start", "select", "hold_cancel"))
    print(f"Done: {summary}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
