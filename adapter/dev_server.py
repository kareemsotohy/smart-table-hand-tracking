"""Serves the adapter demo and plays a scripted hand scene, without a camera.

    python adapter\\dev_server.py                 http://localhost:8000/demo.html
    python adapter\\dev_server.py --port 8080     another HTTP port
    python adapter\\dev_server.py --games "C:\\path\\to\\games"
                                                http://localhost:8000/games/<name>.html

Two servers:
  - HTTP on --port (default 8000) serves the adapter/ folder.
  - WebSocket on --ws-port (default 8765, what the adapter connects to)
    sends hand messages built with messages.py, like the tracker would.

The scene repeats every 20 s, with new hand IDs each round (IDs are never reused):
  hand A comes in, rests on Button 1 (a dwell click), moves to Box 1, grabs
  it, drags it into the drop zone, releases, rests on Button 2; then hand B
  appears and circles (in mode "first" it only gets a dimmed dot); both leave.
Positions assume the demo page's layout (in % of the window). Reload the page
to put Box 1 back.

With --games PATH the HTTP server also serves that folder at /games/ and puts
<script src="/hand-adapter.js"></script> right after <head> in every HTML page
it sends from there. The files on disk are not changed. All games then share one
origin (http://localhost:8000), so one calibration in localStorage serves them all.
/hand-adapter.js always comes from the adapter/ folder. --config FILE adds
per-game adapter options (see adapter/README.md). In this mode the scripted scene
is off, because the real tracker (main.py) uses the WebSocket port; --scene turns
it on anyway.

ScriptedSender is also used by adapter/tests/test_adapter_browser.py and by
adapter/check_games.py.
"""

import argparse
import json
import asyncio
import functools
import html
import http.server
import io
import math
import re
import sys
import urllib.parse
import threading
import time
from pathlib import Path

from websockets.asyncio.server import broadcast, serve

ADAPTER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ADAPTER_DIR.parent))

import messages  # noqa: E402

FPS = 30


class ScriptedSender:
    """A WebSocket server that sends whatever it is told to, to every client.

    The current hands are sent as a frame FPS times a second (set_hands); events
    and raw texts are sent at once. Timestamps are ms since the sender was made.
    """

    def __init__(self, host="127.0.0.1", port=8765, fps=FPS):
        self.host, self.port, self.fps = host, port, fps
        self._hands = {}            # id -> (x, y)
        self._streaming = True
        self._t0 = time.monotonic()
        self._last_ts = -1
        self._loop = None
        self._server = None
        self._thread = None
        self._lock = threading.Lock()

    # --- server --------------------------------------------------------------

    def start(self):
        ready = threading.Event()
        errors = []

        def run():
            loop = asyncio.new_event_loop()
            try:
                self._server = loop.run_until_complete(self._serve())
            except OSError as e:
                errors.append(e)
                ready.set()
                loop.close()
                return
            self.port = self._server.sockets[0].getsockname()[1]
            self._loop = loop
            ready.set()
            loop.create_task(self._stream())
            loop.run_forever()
            loop.run_until_complete(asyncio.sleep(0))
            loop.close()

        self._thread = threading.Thread(target=run, name="scripted-sender", daemon=True)
        self._thread.start()
        ready.wait(5)
        if errors:
            raise errors[0]
        return self

    def stop(self):
        """Close every connection and stop listening (start() again to restart)."""
        loop, server = self._loop, self._server
        if loop is None:
            return

        async def shutdown():
            server.close()
            await server.wait_closed()
            for task in asyncio.all_tasks():
                if task is not asyncio.current_task():
                    task.cancel()

        asyncio.run_coroutine_threadsafe(shutdown(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        self._thread.join(5)
        self._loop = self._server = self._thread = None

    async def _serve(self):
        return await serve(self._handle, self.host, self.port, compression=None)

    @property
    def client_count(self):
        return len(self._server.connections) if self._server else 0

    async def _handle(self, connection):
        async for _ in connection:      # clients send nothing we need
            pass

    async def _stream(self):
        while True:
            if self._streaming:
                with self._lock:
                    hands = dict(self._hands)
                self._send_now(messages.frame(self._ts(), [
                    messages.hand(i, x, y, 0.9) for i, (x, y) in sorted(hands.items())]))
            await asyncio.sleep(1 / self.fps)

    # --- what to send --------------------------------------------------------

    def _ts(self):
        ts = max(int((time.monotonic() - self._t0) * 1000), self._last_ts + 1)
        self._last_ts = ts
        return ts

    def _send_now(self, message):
        text = message if isinstance(message, str) else json.dumps(message)
        if self._server is not None:
            broadcast(self._server.connections, text)

    def _send(self, message):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._send_now, message)

    def set_hands(self, hands):
        """hands: {id: (x, y)} in 0-1; sent with every frame until changed."""
        with self._lock:
            self._hands = dict(hands)

    def event(self, name, hand_id, x, y):
        """Send an event now (and move that hand there)."""
        with self._lock:
            if hand_id in self._hands:
                self._hands[hand_id] = (x, y)
        self._send(messages.event(self._ts(), hand_id, x, y, name=name))

    def raw(self, text):
        """Send any text as it is (for invalid-message tests)."""
        self._send(text)

    def frames(self, on):
        """Stop (False) or resume (True) sending frames, e.g. for a silent tracker."""
        self._streaming = on


# --- the demo scene ---------------------------------------------------------------

BUTTON1 = (0.085, 0.13)
BUTTON2 = (0.235, 0.13)
BOX1 = (0.07, 0.44)
DROP = (0.385, 0.45)
ENTRY = (0.50, 0.95)
ROUND_SECONDS = 20.0


def lerp(a, b, f):
    f = min(max(f, 0.0), 1.0)
    f = f * f * (3 - 2 * f)                 # ease in and out
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


# (start s, end s, what, from, to): "move" goes from -> to, "rest" stays at from.
PATH_A = [
    (0.0, 1.5, "move", ENTRY, BUTTON1),
    (1.5, 3.0, "rest", BUTTON1, None),       # dwell click on Button 1
    (3.0, 4.2, "move", BUTTON1, BOX1),
    (4.2, 4.6, "rest", BOX1, None),          # cursor: grab, so no dwell click
    (4.6, 6.6, "move", BOX1, DROP),          # grabbed at 4.6, released at 6.6
    (6.6, 7.4, "rest", DROP, None),
    (7.4, 8.6, "move", DROP, BUTTON2),
    (8.6, 10.0, "rest", BUTTON2, None),      # dwell click on Button 2
    (10.0, 16.0, "rest", BUTTON2, None),
]
GRAB_AT, RELEASE_AT = 4.6, 6.6
HAND_B = (9.0, 16.0)                         # second hand visible meanwhile


def position_a(r):
    for start, end, what, a, b in PATH_A:
        if start <= r < end:
            return a if what == "rest" else lerp(a, b, (r - start) / (end - start))
    return None


def position_b(r):
    if not HAND_B[0] <= r < HAND_B[1]:
        return None
    angle = 2 * math.pi * (r - HAND_B[0]) / 3.0
    return 0.55 + 0.06 * math.cos(angle), 0.75 + 0.08 * math.sin(angle)


def play(sender, stop_event):
    rnd = 0
    while not stop_event.is_set():
        a_id, b_id = 2 * rnd + 1, 2 * rnd + 2
        print(f"Round {rnd + 1}: hand #{a_id} clicks, drags Box 1, clicks; hand #{b_id} "
              "joins at 9 s", flush=True)
        t0 = time.monotonic()
        grabbed = released = False
        while not stop_event.is_set():
            r = time.monotonic() - t0
            if r >= ROUND_SECONDS:
                break
            hands = {}
            pa, pb = position_a(r), position_b(r)
            if pa:
                hands[a_id] = pa
            if pb:
                hands[b_id] = pb
            sender.set_hands(hands)
            if not grabbed and r >= GRAB_AT:
                grabbed = True
                sender.event("grab", a_id, *BOX1)
            if grabbed and not released and r >= RELEASE_AT:
                released = True
                sender.event("release", a_id, *DROP)
            time.sleep(1 / FPS)
        rnd += 1


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


# --- serving the games folder -----------------------------------------------------------

HEAD_TAG = re.compile(rb"<head(\s[^>]*)?>", re.IGNORECASE)
HTML_TAG = re.compile(rb"<html(\s[^>]*)?>", re.IGNORECASE)
ADAPTER_TAG = b'<script src="/hand-adapter.js"></script>'


def inject_adapter(html, config=None):
    """The page's bytes with the adapter script tag right after <head> (or after
    <html>, or at the very start). config: optional options, set first as
    window.HandAdapterConfig."""
    tag = ADAPTER_TAG
    if config:
        text = json.dumps(config).replace("</", "<\\/")
        tag = b"<script>window.HandAdapterConfig = " + text.encode() + b";</script>" + tag
    match = HEAD_TAG.search(html) or HTML_TAG.search(html)
    at = match.end() if match else 0
    return html[:at] + tag + html[at:]


def config_for(game_configs, name):
    """Options for one game file: "*" first, then the file's own entry on top."""
    if not game_configs:
        return None
    merged = dict(game_configs.get("*", {}))
    merged.update(game_configs.get(name.rsplit("/", 1)[-1], {}))
    merged.update(game_configs.get(name, {}))
    return merged or None


class GamesHandler(QuietHandler):
    """adapter/ at /, the games folder at /games/ with the adapter injected."""

    games_dir = None            # set by make_games_handler
    inject = True
    game_configs = None

    def _game_file(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if not path.startswith("/games/"):
            return None
        root = Path(self.games_dir).resolve()
        target = (root / path[len("/games/"):]).resolve()
        if target != root and root not in target.parents:
            return False                                    # outside the folder
        return target

    def send_head(self):
        target = self._game_file()
        if target is None:
            return super().send_head()                      # adapter/ files
        if target is False or not target.exists():
            self.send_error(404, "File not found")
            return None
        if target.is_dir():
            return self._list_games(target)
        data = target.read_bytes()
        ctype = self.guess_type(str(target))
        if target.suffix.lower() in (".html", ".htm"):
            ctype = "text/html; charset=utf-8"
            if self.inject:
                relative = target.relative_to(Path(self.games_dir).resolve()).as_posix()
                data = inject_adapter(data, config_for(self.game_configs, relative))
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return io.BytesIO(data)

    def _list_games(self, folder):
        root = Path(self.games_dir).resolve()
        entries = []
        for path in folder.iterdir():
            if path.name.startswith(".") or path.is_symlink():
                continue
            page = path / "index.html" if path.is_dir() else path
            if page.is_symlink() or not page.is_file() or page.suffix.lower() not in (".html", ".htm"):
                continue
            url = "/games/" + urllib.parse.quote(page.relative_to(root).as_posix())
            entries.append((path.name, url))
        links = "".join(f'<li><a href="{url}">{html.escape(name)}</a></li>'
                        for name, url in sorted(entries))
        data = (f"<!DOCTYPE html><meta charset=utf-8><title>Games</title>"
                f"<h1>Games</h1><ul>{links}</ul>").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        return io.BytesIO(data)


def make_games_handler(games_dir, inject=True, game_configs=None, adapter_dir=ADAPTER_DIR):
    cls = type("BoundGamesHandler", (GamesHandler,),
               {"games_dir": str(games_dir), "inject": inject, "game_configs": game_configs})
    return functools.partial(cls, directory=str(adapter_dir))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Hand adapter demo: web page + scripted hands")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default 8000)")
    parser.add_argument("--ws-port", type=int, default=8765,
                        help="WebSocket port (default 8765, the adapter's default URL)")
    parser.add_argument("--games", metavar="PATH",
                        help="also serve this folder at /games/, adapter injected")
    parser.add_argument("--no-inject", action="store_true",
                        help="with --games: serve the games unchanged")
    parser.add_argument("--config", metavar="FILE",
                        help='with --games: JSON {"*": {...}, "<file>.html": {...}} of adapter '
                             "options per game")
    parser.add_argument("--desk", action="store_true",
                        help="serve the nine-target check with a real tracker and desktop game settings")
    parser.add_argument("--scene", action="store_true",
                        help="with --games: play the scripted scene anyway")
    args = parser.parse_args(argv)

    if args.desk and (args.scene or args.config or args.no_inject):
        parser.error("--desk supplies its own game settings and requires a real tracker")
    game_configs = None
    if args.desk and args.games:
        args.config = ADAPTER_DIR / "desk.json"
    if args.games:
        if not Path(args.games).is_dir():
            print(f"--games: {args.games} is not a folder.", file=sys.stderr)
            return 1
        if args.config:
            try:
                game_configs = json.loads(Path(args.config).read_text(encoding="utf-8"))
                if not isinstance(game_configs, dict):
                    raise ValueError("the top level must be an object")
            except (OSError, ValueError) as e:
                print(f"--config: cannot use {args.config}: {e}", file=sys.stderr)
                return 1
    elif args.no_inject or args.config or args.scene:
        print("--no-inject, --config and --scene need --games.", file=sys.stderr)
        return 1
    with_scene = not args.desk and (not args.games or args.scene)

    sender = None
    if with_scene:
        try:
            sender = ScriptedSender("127.0.0.1", args.ws_port).start()
        except OSError as e:
            print(f"Cannot use WebSocket port {args.ws_port} ({e.strerror or e}). Is main.py "
                  "or another server running? Stop it or use --ws-port.", file=sys.stderr)
            return 1
    if args.games:
        handler = make_games_handler(args.games, not args.no_inject, game_configs)
    else:
        handler = functools.partial(QuietHandler, directory=str(ADAPTER_DIR))
    try:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError as e:
        if sender:
            sender.stop()
        print(f"Cannot use HTTP port {args.port} ({e.strerror or e}). Use --port.",
              file=sys.stderr)
        return 1
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()

    if args.games:
        print(f"Games: http://localhost:{args.port}/games/ (from {args.games})", flush=True)
    if args.desk:
        print(f"Desk check: http://localhost:{args.port}/desk.html", flush=True)
    if with_scene:
        page = f"http://localhost:{args.port}/demo.html"
        if args.ws_port != 8765:
            page += f"?ws=ws://localhost:{args.ws_port}"
        print(f"Open {page} in Chrome or Edge, click once to start.", flush=True)
    print("Ctrl+C to stop.", flush=True)
    stop_event = threading.Event()
    try:
        if with_scene:
            play(sender, stop_event)
        else:
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        print("Stopped (Ctrl+C).")
    finally:
        stop_event.set()
        httpd.shutdown()
        httpd.server_close()
        if sender:
            sender.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
