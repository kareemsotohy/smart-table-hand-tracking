"""Stands in for the game: connects to the tracker, prints and checks every message.

    python fake_game.py                  one line per message, violations marked
    python fake_game.py --view           also a window with a dot per hand (q to quit)
    python fake_game.py --count 100      exit after 100 messages: code 0 if all valid
    python fake_game.py --quiet          print only violations (and the summary)

The checks follow docs/message-format.md. MessageValidator can be imported by tests.
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path

from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI
from websockets.sync.client import connect

from config import ConfigError, load_config

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.yaml"
CONNECT_TRIES = 5
RETRY_DELAY = 1.0           # seconds between connection attempts
VIEW_SIZE = (640, 360)      # window size in pixels, 16:9 like the default camera
WINDOW = "Fake game (q to quit)"

FRAME_FIELDS = ("type", "version", "timestamp_ms", "hands")
HAND_FIELDS = ("id", "x", "y", "confidence")
EVENT_FIELDS = ("type", "version", "timestamp_ms", "name", "hand_id", "x", "y")
# Event names in version 1 of the format. Other names are valid too (a game
# ignores names it does not know), but are marked in the output.
KNOWN_EVENT_NAMES = ("hold_start", "select", "hold_cancel", "grab", "release")
# A hand may be missing from frames for up to this long and come back with the
# same id (the tracker keeps it meanwhile). Missing longer: lost, id never again.
LOST_AFTER_MS = 300


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class MessageValidator:
    """Checks a stream of messages against the contract. Keeps state between
    messages: the last timestamp and when each hand id was last in a frame.
    An id missing from frames for more than LOST_AFTER_MS must never come back.
    """

    def __init__(self):
        self.last_timestamp = None
        self.last_seen = {}         # hand id -> timestamp_ms of the last frame with it

    def check(self, text):
        """Return (message or None, list of problems). No problems means valid."""
        try:
            msg = json.loads(text)
        except (TypeError, ValueError) as e:
            return None, [f"not valid JSON ({e})"]
        if not isinstance(msg, dict):
            return None, [f"not a JSON object (got {type(msg).__name__})"]

        problems = []
        kind = msg.get("type")
        if kind not in ("frame", "event"):
            return msg, [f"type must be 'frame' or 'event', got {kind!r}"]
        if "version" in msg and (not _is_int(msg["version"]) or msg["version"] != 1):
            problems.append(f"version must be 1, got {msg['version']!r}")

        required = FRAME_FIELDS if kind == "frame" else EVENT_FIELDS
        missing = [f for f in required if f not in msg]
        if missing:
            problems.append(f"missing field(s): {', '.join(missing)}")

        self._check_timestamp(msg, problems)
        if kind == "frame":
            self._check_frame(msg, problems)
        else:
            self._check_event(msg, problems)
        return msg, problems

    def _check_timestamp(self, msg, problems):
        if "timestamp_ms" not in msg:
            return
        t = msg["timestamp_ms"]
        if not _is_int(t) or t < 0:
            problems.append(f"timestamp_ms must be a whole number, 0 or more, got {t!r}")
            return
        if self.last_timestamp is not None and t < self.last_timestamp:
            problems.append(f"timestamp_ms went back from {self.last_timestamp} to {t}")
        self.last_timestamp = t if self.last_timestamp is None else max(t, self.last_timestamp)

    @staticmethod
    def _check_xy(where, obj, problems):
        for key in ("x", "y"):
            if key in obj and not (_is_number(obj[key]) and 0 <= obj[key] <= 1):
                problems.append(f"{where}{key} must be a number from 0 to 1, got {obj[key]!r}")

    def _check_frame(self, msg, problems):
        hands = msg.get("hands")
        if "hands" in msg and not isinstance(hands, list):
            problems.append(f"hands must be a list, got {type(hands).__name__}")
            return
        ids = []
        for i, hand in enumerate(hands or []):
            where = f"hands[{i}]."
            if not isinstance(hand, dict):
                problems.append(f"hands[{i}] must be an object")
                continue
            missing = [f for f in HAND_FIELDS if f not in hand]
            if missing:
                problems.append(f"hands[{i}] missing field(s): {', '.join(missing)}")
            self._check_xy(where, hand, problems)
            if "confidence" in hand and not _is_number(hand["confidence"]):
                problems.append(f"{where}confidence must be a number, got {hand['confidence']!r}")
            if "id" in hand:
                if _is_int(hand["id"]):
                    ids.append(hand["id"])
                else:
                    problems.append(f"{where}id must be a whole number, got {hand['id']!r}")

        current = set(ids)
        if len(current) != len(ids):
            problems.append(f"the same hand id appears twice: {sorted(ids)}")
        t = msg.get("timestamp_ms")
        if not _is_int(t):
            return                  # already reported; cannot tell how long a hand was gone
        reused = sorted(i for i in current
                        if i in self.last_seen and t - self.last_seen[i] > LOST_AFTER_MS)
        if reused:
            problems.append(f"hand id(s) {reused} reused after the hand was gone for more "
                            f"than {LOST_AFTER_MS} ms")
        for i in current:
            self.last_seen[i] = t

    def _check_event(self, msg, problems):
        if "name" in msg and not isinstance(msg["name"], str):
            problems.append(f"name must be text, got {msg['name']!r}")
        if "hand_id" in msg and not _is_int(msg["hand_id"]):
            problems.append(f"hand_id must be a whole number, got {msg['hand_id']!r}")
        self._check_xy("", msg, problems)


def describe(msg):
    """One compact line for a valid message."""
    t = msg.get("timestamp_ms")
    if msg.get("type") == "frame":
        hands = msg.get("hands") or []
        text = "  ".join(f"#{h.get('id')} ({h.get('x'):.2f},{h.get('y'):.2f})" for h in hands)
        return f"frame  t={t:>7} ms  {text or 'no hands'}"
    name = msg.get("name")
    note = "" if name in KNOWN_EVENT_NAMES else "  (unknown event name, a game ignores it)"
    return (f"EVENT  t={t:>7} ms  {name} by hand #{msg.get('hand_id')} "
            f"at ({msg.get('x'):.2f},{msg.get('y'):.2f}){note}")


def connect_with_retry(url, tries, delay, out):
    for attempt in range(1, tries + 1):
        try:
            # legacy=True: connect now and return the connection (closed by main()).
            return connect(url, open_timeout=3, close_timeout=1, proxy=None, legacy=True)
        except (OSError, TimeoutError, InvalidHandshake) as e:
            reason = getattr(e, "strerror", None) or str(e) or type(e).__name__
            print(f"Cannot connect to {url} (try {attempt}/{tries}): {reason}", file=out)
            if attempt < tries:
                time.sleep(delay)
    return None


class View:
    """OpenCV window: a dot and id per hand, a ring on select events."""

    def __init__(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        self.hands = []
        self.flashes = []           # (x, y, hand_id, until)
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)

    def update(self, msg):
        if msg.get("type") == "frame":
            self.hands = [h for h in msg.get("hands") or []]
        elif msg.get("type") == "event":
            self.flashes.append((msg.get("x"), msg.get("y"), msg.get("hand_id"),
                                 msg.get("name"), time.monotonic() + 0.6))

    def show(self):
        """Draw and handle keys. Returns False when the window should close."""
        cv2, w, h = self.cv2, *VIEW_SIZE
        img = self.np.full((h, w, 3), 30, self.np.uint8)
        for hand in self.hands:
            hid = hand.get("id", 0)
            colour = ((hid * 70) % 200 + 55, (hid * 130) % 200 + 55, (hid * 190) % 200 + 55)
            p = (int(hand["x"] * (w - 1)), int(hand["y"] * (h - 1)))
            cv2.circle(img, p, 10, colour, -1, cv2.LINE_AA)
            cv2.putText(img, f"#{hid}", (p[0] + 14, p[1] + 6), cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, colour, 2, cv2.LINE_AA)
        now = time.monotonic()
        self.flashes = [f for f in self.flashes if f[4] > now]
        for x, y, hid, name, _ in self.flashes:
            p = (int(x * (w - 1)), int(y * (h - 1)))
            colour = {"select": (0, 255, 255), "hold_start": (255, 200, 0),
                      "hold_cancel": (80, 80, 255)}.get(name, (200, 200, 200))
            cv2.circle(img, p, 24, colour, 3, cv2.LINE_AA)
            cv2.putText(img, f"{name} #{hid}", (p[0] - 40, p[1] - 30), cv2.FONT_HERSHEY_SIMPLEX,
                        0.6, colour, 2, cv2.LINE_AA)
        cv2.putText(img, f"{len(self.hands)} hand(s)", (10, 25), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6, (200, 200, 200), 1, cv2.LINE_AA)
        cv2.imshow(WINDOW, img)
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), ord("Q")):
            return False
        return cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) >= 1

    def close(self):
        self.cv2.destroyAllWindows()


def default_url(config_path):
    config = load_config(config_path)
    host = config.host
    if host in ("0.0.0.0", "::", ""):
        host = "localhost"      # listening on all addresses: connect locally
    return f"ws://{host}:{config.port}"


def main(argv=None, out=None):
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="Fake game: prints and checks tracker messages")
    parser.add_argument("--url", help="WebSocket address (default: from config.yaml)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help="config file used for the default --url")
    parser.add_argument("--view", action="store_true", help="show a window with the hands")
    parser.add_argument("--count", type=int, metavar="N",
                        help="exit after N messages: code 0 if all valid, 1 otherwise")
    parser.add_argument("--quiet", action="store_true", help="print only violations")
    args = parser.parse_args(argv)
    if args.count is not None and args.count < 1:
        parser.error("--count must be 1 or more")

    url = args.url
    if url is None:
        try:
            url = default_url(args.config)
        except ConfigError as e:
            print(f"Config error in {e}", file=sys.stderr)
            return 2

    try:
        ws = connect_with_retry(url, CONNECT_TRIES, RETRY_DELAY, out)
    except InvalidURI as e:
        print(f"Invalid --url: {e}", file=sys.stderr)
        return 2
    if ws is None:
        print(f"Gave up: no tracker at {url}. Start it first, for example with "
              "'python scripts\\fake_tracker.py'.", file=sys.stderr)
        return 1
    print(f"Connected to {url}", file=out)

    validator = MessageValidator()
    view = View() if args.view else None
    received = frames = events = invalid = 0
    reason = None
    try:
        with ws:
            while args.count is None or received < args.count:
                try:
                    text = ws.recv(timeout=0.02 if view else 0.5)
                except TimeoutError:
                    text = None
                except ConnectionClosed as e:
                    rcvd = e.rcvd
                    if rcvd is None:
                        reason = "connection lost"
                    else:
                        why = f" {rcvd.reason}" if rcvd.reason else ""
                        reason = f"server closed the connection (code {rcvd.code}{why})"
                    break
                if text is not None:
                    received += 1
                    msg, problems = validator.check(text)
                    if isinstance(msg, dict):
                        frames += msg.get("type") == "frame"
                        events += msg.get("type") == "event"
                    if problems:
                        invalid += 1
                        print(f"!! INVALID message {received}: {'; '.join(problems)}", file=out)
                        print(f"   raw: {str(text)[:200]}", file=out)
                    elif not args.quiet:
                        print(describe(msg), file=out)
                    if view and not problems:
                        view.update(msg)
                if view and not view.show():
                    reason = "window closed"
                    break
    except KeyboardInterrupt:
        reason = "Ctrl+C"
    finally:
        if view:
            view.close()

    if reason:
        print(f"Stopped: {reason}.", file=out)
    print(f"Received {received} messages ({frames} frames, {events} events), "
          f"{invalid} invalid.", file=out)
    if args.count is not None and received < args.count:
        print(f"Expected {args.count} messages, got {received}.", file=out)
        return 1
    return 1 if invalid else 0


if __name__ == "__main__":
    sys.exit(main())
