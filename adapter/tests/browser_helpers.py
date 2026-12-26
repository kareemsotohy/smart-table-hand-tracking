"""Shared helpers for the browser tests (Playwright + the scripted sender)."""

import json
import time
from pathlib import Path

ADAPTER = Path(__file__).resolve().parent.parent
DEMO_URL = (ADAPTER / "demo.html").as_uri()
SCRIPT_URL = (ADAPTER / "hand-adapter.js").as_uri()
WIDTH, HEIGHT = 1000, 700
EMPTY = (0.55, 0.92)            # a spot with nothing on it


class Page:
    """A demo page plus the console and page errors it produced."""

    def __init__(self, browser, sender, allowed_errors=(), url=DEMO_URL, **config):
        self.context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT})
        self.page = self.context.new_page()
        self.errors, self.warnings = [], []
        self.allowed_errors = allowed_errors
        self.page.on("console", self._console)
        self.page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        options = {"url": f"ws://127.0.0.1:{sender.port}", "requireStart": False, **config}
        self.page.add_init_script(f"window.HandAdapterConfig = {json.dumps(options)};")
        self.page.goto(url)
        if config.get("_no_wait") is None:
            self.wait("HandAdapter.status === 'connected'")

    def _console(self, msg):
        if msg.type == "error":
            if not any(msg.text.startswith(a) for a in self.allowed_errors):
                self.errors.append(msg.text)
        elif msg.type == "warning":
            self.warnings.append(msg.text)

    def js(self, expression, arg=None):
        return self.page.evaluate(expression, arg)

    def wait(self, expression, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.js(expression):
                return
            time.sleep(0.02)
        raise AssertionError(f"timed out waiting for: {expression}")

    def center(self, selector):
        """Centre of an element in 0-1 screen coordinates (also inside the iframe)."""
        return tuple(self.js("""(sel) => {
            let el = document.querySelector(sel), dx = 0, dy = 0;
            if (!el) {
                const f = document.getElementById('frame');
                const fr = f.getBoundingClientRect();
                dx = fr.left + f.clientLeft; dy = fr.top + f.clientTop;
                el = f.contentDocument.querySelector(sel);
            }
            const r = el.getBoundingClientRect();
            return [(dx + r.left + r.width / 2) / innerWidth, (dy + r.top + r.height / 2) / innerHeight];
        }""", selector))

    def count(self, selector):
        return int(self.js("(s) => document.querySelector(s + ' .count').textContent", selector))

    def events(self, type=None, pointer_id=None):
        evs = self.js("window.demoEvents")
        return [e for e in evs if (type is None or e["type"] == type)
                and (pointer_id is None or e.get("pointerId") == pointer_id)]

    def types(self, pointer_id=101):
        return [e["type"] for e in self.events(pointer_id=pointer_id) if e["type"] != "pointermove"]

    def close(self):
        self.context.close()


def glide(sender, hand_id, start, end, seconds=0.6, steps=20, others=None):
    """Move a hand from start to end in steps (frames keep being sent)."""
    for i in range(1, steps + 1):
        f = i / steps
        pos = (start[0] + (end[0] - start[0]) * f, start[1] + (end[1] - start[1]) * f)
        sender.set_hands({**(others or {}), hand_id: pos})
        time.sleep(seconds / steps)
