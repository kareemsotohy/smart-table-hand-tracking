"""Checks the real games with the hand adapter, without changing them.

    python adapter\\check_games.py --games "C:\\path\\to\\games"
    python adapter\\check_games.py --games ... --only toyshop --headed

Local only (not in CI): it needs the game files, which belong to the game team.
They are read, never copied or changed. The adapter is put into each page by
Playwright (add_init_script), like dev_server.py --games does over HTTP.

For every .html file in the folder, one at a time:
  a. load it without the adapter, then with it, and report only the NEW console
     errors, page errors and failed requests;
  b. list visible elements (> 20 px) with click / pointerdown / pointerup
     listeners, and which of them a dwell would miss (HandAdapter.inspect);
  c. dwell on up to 10 clickable elements with a scripted hand and record whether
     the page reacted (a listener fired, DOM or class change, navigation);
  d. grab, move 200 px and release elements that look draggable, and record
     whether pointermove / pointerup reached page listeners and whether anything
     threw (it does not judge whether the game accepted the move);
  e. iframes: elements found inside, and whether a dwell click reached them;
  f. two hands in mode "all" dwelling on two elements at once;
  g. screenshots before and after each probe.
The results go to report.md in --out (default adapter/reports/<timestamp>/,
git-ignored, because the screenshots show the games).

Needs: pip install -r adapter/requirements-test.txt; python -m playwright install chromium
"""

import argparse
import datetime
import http.server
import json
import re
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ADAPTER_DIR.parent))

from adapter.dev_server import ScriptedSender, make_games_handler  # noqa: E402

VIEWPORT = {"width": 1280, "height": 800}
LOAD_TIMEOUT_MS = 180_000
SETTLE_S = 3.0
MAX_DWELL_PROBES = 10
MAX_DRAG_PROBES = 3
MAX_TRIES_PER_ELEMENT = 3       # the same Next button often leads through several screens
DRAG_ATTEMPTS = 5               # a game ignores grabs while it talks: try again ...
DRAG_RETRY_S = 10               # ... after this long
WAIT_FOR_TARGETS_S = 30         # nothing left to try: wait this long for a new screen (narration)
MIN_SIZE_PX = 20
DRAG_PX = 200
CORNER_FRACTION = 0.15          # a clickable this close to two edges: maybe a researcher corner
CIRCLES_KEY = "dawaer.settings"

# Runs in every frame before the page's own scripts, after the adapter. Wraps
# addEventListener to log every call of a page listener (target, type, threw), keeps
# the elements that got click/pointer listeners, notices inline handlers, and counts
# DOM changes (childList/characterData) and class changes.
PROBE_JS = r"""
(() => {
  if (window.__probe) return;
  const P = window.__probe = { log: [], counts: {}, mut: 0, cls: 0, targets: new Map(),
                               pageLevel: {} };
  const CLICKY = ["click", "pointerdown", "pointerup"];
  const LOGGED = new Set(CLICKY.concat(["pointermove", "pointercancel", "mousedown",
                                        "mouseup", "mousemove", "touchstart", "touchend"]));
  const add = EventTarget.prototype.addEventListener;
  const remove = EventTarget.prototype.removeEventListener;
  const wrappers = new WeakMap();
  const record = (type, target, threw, inline) => {
    P.counts[type] = (P.counts[type] || 0) + 1;
    if (P.log.length < 100000) P.log.push({ type, el: target, threw, inline: !!inline });
  };
  const note = (el, type) => {
    if (!el || el.nodeType !== 1 || !CLICKY.includes(type)) return;
    if (!P.targets.has(el)) P.targets.set(el, new Set());
    P.targets.get(el).add(type);
  };
  EventTarget.prototype.addEventListener = function (type, listener, options) {
    if (!listener || !LOGGED.has(type) ||
        (typeof listener !== "function" && typeof listener !== "object")) {
      return add.call(this, type, listener, options);
    }
    note(this, type);
    if (CLICKY.includes(type) && (this === window || this === document ||
        this === document.documentElement || this === document.body)) {
      const who = this === window ? "window" : this === document ? "document"
        : this.localName;
      P.pageLevel[who + " " + type] = (P.pageLevel[who + " " + type] || 0) + 1;
    }
    let w = wrappers.get(listener);
    if (!w) {
      w = function (e) {
        let threw = false;
        try {
          return typeof listener === "function" ? listener.call(this, e) : listener.handleEvent(e);
        } catch (err) {
          threw = true;
          throw err;
        } finally {
          record(e.type, e.currentTarget, threw, false);
        }
      };
      wrappers.set(listener, w);
    }
    return add.call(this, type, w, options);
  };
  EventTarget.prototype.removeEventListener = function (type, listener, options) {
    const w = listener && wrappers.get(listener);
    return remove.call(this, type, w || listener, options);
  };
  for (const type of CLICKY) {                        // el.onclick = fn
    const d = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "on" + type);
    if (!d || !d.set) continue;
    Object.defineProperty(HTMLElement.prototype, "on" + type, {
      configurable: true, enumerable: d.enumerable, get: d.get,
      set(v) { if (typeof v === "function") note(this, type); return d.set.call(this, v); },
    });
  }
  for (const type of LOGGED) {                        // inline handlers: onclick="..."
    add.call(window, type, (e) => {
      for (const n of e.composedPath()) {
        if (n && n.nodeType === 1 && typeof n["on" + type] === "function") record(type, n, false, true);
      }
    }, true);
  }
  P.sent = {};                                       // dispatched, per type and pointer
  for (const type of ["pointerdown", "pointermove", "pointerup", "pointercancel"]) {
    add.call(window, type, (e) => {
      const k = type + ":" + e.pointerId;
      P.sent[k] = (P.sent[k] || 0) + 1;
    }, true);
  }
  new MutationObserver((list) => {
    for (const m of list) {
      if (m.type === "attributes") P.cls++;
      else P.mut++;
    }
  }).observe(document, { subtree: true, childList: true, characterData: true,
                         attributes: true, attributeFilter: ["class"] });
})();
"""

# Evaluated in one frame: the visible elements with click/pointer listeners, with
# what a dwell would do there. Positions are in top-level CSS pixels.
COLLECT_JS = r"""
(minSize) => {
  const P = window.__probe;
  const HA = window.top.HandAdapter;
  const CLICKY = ["click", "pointerdown", "pointerup"];
  const els = new Map();
  if (P) for (const [el, types] of P.targets) els.set(el, new Set(types));
  for (const el of document.querySelectorAll("[onclick],[onpointerdown],[onpointerup]")) {
    if (!els.has(el)) els.set(el, new Set());
  }
  for (const [el, types] of els) {
    for (const t of CLICKY) if (typeof el["on" + t] === "function") types.add(t);
  }
  const cssPath = (el) => {
    if (el.id && document.querySelectorAll("#" + CSS.escape(el.id)).length === 1) {
      return "#" + CSS.escape(el.id);
    }
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && parts.length < 5; n = n.parentElement) {
      if (n.id && document.querySelectorAll("#" + CSS.escape(n.id)).length === 1) {
        parts.unshift("#" + CSS.escape(n.id));
        break;
      }
      let part = n.localName;
      const cls = [...n.classList].slice(0, 2).map((c) => "." + CSS.escape(c)).join("");
      part += cls;
      const parent = n.parentElement;
      if (parent) {
        const same = [...parent.children].filter((c) => c.localName === n.localName);
        if (same.length > 1) part += `:nth-of-type(${same.indexOf(n) + 1})`;
      }
      parts.unshift(part);
      if (n === document.body) break;
    }
    return parts.join(" > ");
  };
  let ox = 0, oy = 0;
  for (let w = window; w !== w.top && w.frameElement; w = w.parent) {
    const f = w.frameElement, r = f.getBoundingClientRect();
    ox += r.left + f.clientLeft;
    oy += r.top + f.clientTop;
  }
  const out = [];
  let index = 0;
  for (const [el, types] of els) {
    if (!el.isConnected || el === document.body || el === document.documentElement) continue;
    if (!types.size) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= minSize || r.height <= minSize) continue;
    if (el.checkVisibility &&
        !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) continue;
    const top = document.elementFromPoint(cx, cy);
    const hittable = !!top && (top === el || el.contains(top));
    const info = HA ? HA.inspect(hittable ? top : el) : { clickable: false, root: null, reason: "no adapter" };
    const related = info.root && (info.root === el || el.contains(info.root) || info.root.contains(el));
    const cs = getComputedStyle(el);
    const key = "__probeIndex";
    el[key] = el[key] || (++window.__probeSeq || (window.__probeSeq = 1));
    if (P) (P.byId || (P.byId = {}))[el[key]] = el;   // found again even after removal
    out.push({
      id: el[key],
      selector: cssPath(el),
      text: (el.innerText || el.getAttribute("aria-label") || el.title || "").trim().slice(0, 40),
      x: Math.round(r.left + ox), y: Math.round(r.top + oy),
      w: Math.round(r.width), h: Math.round(r.height),
      cx: cx + ox, cy: cy + oy,
      types: [...types].sort(),
      cursor: cs.cursor, touchAction: cs.touchAction,
      hittable,
      topSelector: top && !hittable ? cssPath(top) : null,
      dwell: !!(hittable && info.clickable && related),
      dwellReason: info.reason,
      dwellRoot: info.root && info.root !== el ? cssPath(info.root) : null,
    });
  }
  return out;
}
"""

# Evaluated in one frame: did a listener on / inside / around (below body) the element
# with this probe id fire since log index `since`?
FIRED_JS = r"""
([id, since, types]) => {
  const P = window.__probe;
  if (!P) return { fired: [], threw: 0 };
  const target = (P.byId && P.byId[id]) || null;
  const fired = new Set();
  let threw = 0;
  for (const e of P.log.slice(since)) {
    if (!types.includes(e.type)) continue;
    const el = e.el;
    if (!el || el.nodeType !== 1 || !target) continue;
    if (el === document.body || el === document.documentElement) continue;
    if (target === el || target.contains(el) || el.contains(target)) {
      fired.add(e.type);
      if (e.threw) threw++;
    }
  }
  return { fired: [...fired].sort(), threw, found: !!target };
}
"""

STATE_JS = r"""
() => {
  const P = window.__probe;
  return P ? { log: P.log.length, mut: P.mut, cls: P.cls } : { log: 0, mut: 0, cls: 0 };
}
"""

# Every listener call since `since`, whatever the target (window and document too).
ANY_FIRED_JS = r"""
(since) => {
  const P = window.__probe;
  const out = {};
  let threw = 0;
  if (!P) return { types: out, threw };
  for (const e of P.log.slice(since)) {
    out[e.type] = (out[e.type] || 0) + 1;
    if (e.threw) threw++;
  }
  return { types: out, threw };
}
"""


# --- helpers ---------------------------------------------------------------------------------

def slug(index, name):
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "-", Path(name).stem).strip("-").lower()[:40]
    return f"{index:02d}-{ascii_part or 'game'}"


def md_escape(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def is_circles_game(path):
    try:
        return CIRCLES_KEY.encode() in path.read_bytes()
    except OSError:
        return False


class Collector:
    """Console errors, page errors and failed requests of one page."""

    def __init__(self, page):
        self.console, self.page_errors, self.failed = [], [], []
        page.on("console", self._console)
        page.on("pageerror", lambda e: self.page_errors.append(str(e).split("\n")[0][:300]))
        page.on("requestfailed", self._failed)

    def _console(self, msg):
        if msg.type == "error":
            self.console.append(msg.text[:300])

    def _failed(self, request):
        url = request.url
        if url.startswith("data:"):
            url = url[:60] + "..."
        self.failed.append(f"{url[:200]} ({request.failure or 'failed'})")


def normalise(message):
    """Error text without things that change between loads (blob ids, line:col)."""
    message = re.sub(r"blob:[^\s)]+", "blob:...", message)
    return re.sub(r":\d+:\d+", "", message)


def new_items(items, baseline):
    seen = {normalise(b) for b in baseline}
    out = []
    for item in items:
        if normalise(item) not in seen and item not in out:
            out.append(item)
    return out


# --- one game -----------------------------------------------------------------------------------

class GameCheck:
    def __init__(self, ctx, index, path):
        self.ctx = ctx                       # the Checker
        self.index, self.path, self.name = index, path, path.name
        self.slug = slug(index, path.name)
        self.shots = ctx.out / self.slug
        self.url = ctx.base + "/games/" + urllib.parse.quote(path.name)
        self.circles = is_circles_game(path)
        self.hand_id = 1000 * index
        self.result = {
            "name": self.name, "slug": self.slug, "circles": self.circles,
            "loads": None, "load_error": None,
            "baseline": {}, "adapter": {}, "new_errors": [], "probe_errors": [],
            "elements": {}, "dwell_probes": [], "drag_probes": [], "two_hands": None,
            "notes": [],
        }

    # --- pages ---

    def new_page(self, adapter, mode="first"):
        context = self.ctx.browser.new_context(viewport=VIEWPORT)
        if self.circles:
            context.add_init_script(
                "try { localStorage.setItem(%s, %s); } catch (e) {}"
                % (json.dumps(CIRCLES_KEY), json.dumps(json.dumps({"input": "mouse"}))))
        if adapter:
            config = {"url": f"ws://127.0.0.1:{self.ctx.sender.port}", "requireStart": False,
                      "tap": "dwell", "mode": mode, "dwellMs": self.ctx.dwell_ms,
                      "showBadge": False}
            context.add_init_script(
                "if (window === window.top) window.HandAdapterConfig = %s;" % json.dumps(config))
            context.add_init_script(path=str(ADAPTER_DIR / "hand-adapter.js"))
        context.add_init_script(PROBE_JS)
        page = context.new_page()
        page.on("popup", lambda p: p.close())         # window.open from a probe
        page.set_default_timeout(60_000)
        collector = Collector(page)
        navigations = []
        page.on("framenavigated",
                lambda f: navigations.append(f.url) if f == page.main_frame else None)
        return context, page, collector, navigations

    def load(self, page):
        page.goto(self.url, wait_until="load", timeout=LOAD_TIMEOUT_MS)
        time.sleep(SETTLE_S)

    def wait_connected(self, page):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = page.evaluate("() => window.HandAdapter ? HandAdapter.status : 'missing'")
            if status == "connected":
                return True
            time.sleep(0.2)
        self.result["notes"].append(f"Adapter status stayed '{status}'.")
        return False

    def next_hand(self):
        self.hand_id += 1
        return self.hand_id

    def shot(self, page, label):
        self.shots.mkdir(parents=True, exist_ok=True)
        file = self.shots / f"{label}.png"
        try:
            page.screenshot(path=str(file), timeout=60_000)
            return f"{self.slug}/{file.name}"
        except Exception as e:                    # a screenshot is not worth a failed game
            return f"(screenshot failed: {type(e).__name__})"

    def frames(self, page):
        out = []
        for frame in page.frames:
            try:
                if frame.evaluate("() => !!window.__probe"):
                    out.append(frame)
            except Exception:
                pass
        return out

    def frame_label(self, page, frame):
        if frame == page.main_frame:
            return "main"
        try:
            element = frame.frame_element()
            ident = element.evaluate("e => e.id ? '#' + e.id : e.localName")
        except Exception:
            ident = "iframe"
        return f"iframe {ident}"

    def collect(self, page):
        """All visible listener elements, in every frame: [(frame, label, info)]."""
        out = []
        for frame in self.frames(page):
            label = self.frame_label(page, frame)
            try:
                for info in frame.evaluate(COLLECT_JS, MIN_SIZE_PX):
                    info["frame"] = label
                    out.append((frame, label, info))
            except Exception as e:
                self.result["notes"].append(f"Could not list elements in {label}: {e}")
        return out

    def page_level(self, page):
        out = {}
        for frame in self.frames(page):
            label = self.frame_label(page, frame)
            try:
                got = frame.evaluate("() => window.__probe ? window.__probe.pageLevel : {}")
            except Exception:
                continue
            for k, v in got.items():
                out[f"{label}: {k}"] = v
        return out

    def remember(self, items):
        for _, label, info in items:
            key = (label, info["selector"])
            old = self.result["elements"].get(key)
            if old is None or (info["hittable"] and not old["hittable"]) or \
                    (info["hittable"] == old["hittable"] and info["dwell"] and not old["dwell"]):
                self.result["elements"][key] = info         # keep its most reachable state

    def states(self, page):
        out = {}
        for frame in self.frames(page):
            try:
                out[frame] = frame.evaluate(STATE_JS)
            except Exception:
                pass
        return out

    def to_unit(self, px, py):
        return (min(max(px / VIEWPORT["width"], 0.0), 1.0),
                min(max(py / VIEWPORT["height"], 0.0), 1.0))

    # --- a. loading ---

    def check_loading(self):
        context, page, col, _ = self.new_page(adapter=False)
        try:
            self.load(page)
            self.result["loads"] = True
        except Exception as e:
            self.result["loads"] = False
            self.result["load_error"] = f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
        finally:
            self.result["baseline"] = {"console": col.console, "page": col.page_errors,
                                       "failed": col.failed}
            context.close()

    # --- c. one dwell probe ---

    def dwell_probe(self, page, nav, frame, label, info, n):
        before_shot = self.shot(page, f"{n:02d}-dwell-before")
        before = self.states(page)
        url_before, navs_before = page.url, len(nav)
        x, y = self.to_unit(info["cx"], info["cy"])
        hand = self.next_hand()
        self.ctx.sender.set_hands({hand: (x, y)})
        time.sleep(self.ctx.dwell_ms / 1000 + 0.8)
        self.ctx.sender.set_hands({})
        time.sleep(0.8)
        probe = {"n": n, "selector": info["selector"], "frame": label, "text": info["text"],
                 "reason": info["dwellReason"], "before": before_shot}
        try:
            fired = frame.evaluate(FIRED_JS, [info["id"], before.get(frame, {}).get("log", 0),
                                              ["click", "pointerdown", "pointerup"]])
        except Exception:
            fired = {"fired": [], "threw": 0, "found": False}
        after = self.states(page)
        mut = sum(after.get(f, {}).get("mut", 0) - s["mut"] for f, s in before.items())
        cls = sum(after.get(f, {}).get("cls", 0) - s["cls"] for f, s in before.items())
        navigated = page.url != url_before or len(nav) > navs_before
        idle = self.result.get("idle", {"mut": 0, "cls": 0})
        dom_changed = mut > 2 * idle["mut"] + 3
        cls_changed = cls > 2 * idle["cls"] + 1
        probe.update({
            "fired": fired["fired"], "threw": fired["threw"],
            "mutations": mut, "class_changes": cls, "navigated": navigated,
            "dom_changed": dom_changed, "class_changed": cls_changed,
            "reacted": bool(fired["fired"] and "click" in fired["fired"]) or navigated
                       or dom_changed or cls_changed or bool(fired["fired"]),
            "after": self.shot(page, f"{n:02d}-dwell-after"),
        })
        return probe

    # --- d. one drag probe ---

    def sent(self, page, pointer_id):
        """Pointer events dispatched to the pages (all frames) for one pointer: {type: n}."""
        out = {}
        for frame in self.frames(page):
            try:
                got = frame.evaluate("() => window.__probe ? window.__probe.sent : {}")
            except Exception:
                continue
            for k, v in got.items():
                t, _, pid = k.partition(":")
                if pid == str(pointer_id):
                    out[t] = out.get(t, 0) + v
        return out

    def drag_probe(self, page, frame, label, info, n):
        """Grab, move, release; again later if the game ignored it (no move listener ran)."""
        for attempt in range(1, DRAG_ATTEMPTS + 1):
            result = self.drag_once(page, label, info, n, attempt)
            result["attempts"] = attempt
            if result["pointermove"] or not result["sent_move"] or attempt == DRAG_ATTEMPTS:
                return result
            time.sleep(DRAG_RETRY_S)
            # Still there? (selectors of the probed element in its frame)
            fresh = [i for f, l, i in self.collect(page)
                     if l == label and i["selector"] == info["selector"] and i["hittable"]]
            if not fresh:
                return result
            info = fresh[0]
        return result

    def drag_once(self, page, label, info, n, attempt):
        suffix = "" if attempt == 1 else f"-try{attempt}"
        before_shot = self.shot(page, f"{n:02d}-drag-before{suffix}")
        before = self.states(page)
        errors_before = len(self.adapter_collector.page_errors)
        x, y = self.to_unit(info["cx"], info["cy"])
        dx = DRAG_PX / VIEWPORT["width"]
        if x + dx > 0.98:
            dx = -dx
        hand = self.next_hand()
        send = self.ctx.sender
        send.set_hands({hand: (x, y)})
        time.sleep(0.3)
        send.event("grab", hand, x, y)
        time.sleep(0.1)
        steps = 15
        for i in range(1, steps + 1):
            send.set_hands({hand: (x + dx * i / steps, y)})
            time.sleep(0.05)
        time.sleep(0.15)
        send.event("release", hand, x + dx, y)
        time.sleep(0.3)
        send.set_hands({})
        time.sleep(0.8)
        reached, threw = {}, 0
        for f, s in before.items():
            try:
                got = f.evaluate(ANY_FIRED_JS, s["log"])
            except Exception:
                continue
            for t, c in got["types"].items():
                reached[t] = reached.get(t, 0) + c
            threw += got["threw"]
        new_errors = self.adapter_collector.page_errors[errors_before:]
        sent = self.sent(page, 100 + hand)
        return {"n": n, "selector": info["selector"], "frame": label,
                "sent_move": sent.get("pointermove", 0), "sent_up": sent.get("pointerup", 0),
                "why": ("cursor " + info["cursor"]) if "grab" in info["cursor"]
                       else "pointerdown + touch-action none",
                "pointerdown": reached.get("pointerdown", 0),
                "pointermove": reached.get("pointermove", 0),
                "pointerup": reached.get("pointerup", 0),
                "threw": threw, "page_errors": new_errors,
                "before": before_shot, "after": self.shot(page, f"{n:02d}-drag-after{suffix}")}

    # --- a (with adapter), b, c, d, e ---

    def check_with_adapter(self):
        context, page, col, nav = self.new_page(adapter=True)
        self.adapter_collector = col
        try:
            self.load(page)
            self.wait_connected(page)
            self.result["adapter_loaded"] = page.evaluate("() => !!window.HandAdapter")
            # Idle DOM activity over one probe's length, to tell reactions from animations.
            s0 = self.states(page)
            time.sleep(self.ctx.dwell_ms / 1000 + 1.6)
            s1 = self.states(page)
            self.result["idle"] = {
                "mut": sum(s1.get(f, {}).get("mut", 0) - s["mut"] for f, s in s0.items()),
                "cls": sum(s1.get(f, {}).get("cls", 0) - s["cls"] for f, s in s0.items())}
            first = self.collect(page)
            self.remember(first)
            self.result["initial_count"] = len(first)
            self.explore(page, nav)
            self.result["page_level"] = self.page_level(page)
        finally:
            self.result["adapter"] = {"console": col.console, "page": col.page_errors,
                                      "failed": col.failed}
            context.close()

    def candidates(self, page, probed, dragged):
        items = self.collect(page)
        self.remember(items)
        drags = [(f, l, i) for f, l, i in items if i["hittable"]
                 and (l, i["selector"]) not in dragged
                 and ("grab" in i["cursor"] or
                      ("pointerdown" in i["types"] and "click" not in i["types"]
                       and i["touchAction"] == "none"))]
        clicks = [(f, l, i) for f, l, i in items
                  if i["dwell"] and probed.get((l, i["selector"]), 0) < MAX_TRIES_PER_ELEMENT]
        clicks.sort(key=lambda t: self.retry_rank(probed, (t[1], t[2]["selector"])))
        if len(self.result["drag_probes"]) >= MAX_DRAG_PROBES:
            drags = []
        if len(self.result["dwell_probes"]) >= MAX_DWELL_PROBES:
            clicks = []
        return drags, clicks

    def retry_rank(self, probed, key):
        """Untried first, then those whose last try changed the screen, then the rest."""
        tries = probed.get(key, 0)
        return (tries > 0, key not in self.advanced, tries)

    def explore(self, page, nav):
        """Probe what is on screen; a probe may open a new screen with new targets."""
        probed, dragged = {}, set()          # probed: (frame, selector) -> tries
        self.advanced = set()                # keys whose last dwell changed the screen
        n = 0
        while len(self.result["dwell_probes"]) < MAX_DWELL_PROBES or \
                len(self.result["drag_probes"]) < MAX_DRAG_PROBES:
            if not page.url.startswith(self.ctx.base + "/games/"):
                self.result["notes"].append(f"The page went to {page.url[:120]}; probing stopped.")
                break
            drags, clicks = self.candidates(page, probed, dragged)
            deadline = time.monotonic() + WAIT_FOR_TARGETS_S
            while not drags and not clicks and time.monotonic() < deadline:
                time.sleep(1.0)                     # e.g. narration before a Next button
                drags, clicks = self.candidates(page, probed, dragged)
            # The iframe first, if it has something and none of it was tried yet.
            if not any(p["frame"] != "main" for p in self.result["dwell_probes"]):
                clicks.sort(key=lambda t: (self.retry_rank(probed, (t[1], t[2]["selector"])),
                                           t[1] == "main"))
            n += 1
            if drags:
                f, l, i = drags[0]
                dragged.add((l, i["selector"]))
                self.run_probe(lambda: self.drag_probe(page, f, l, i, n),
                               self.result["drag_probes"], i["selector"])
            elif clicks:
                f, l, i = clicks[0]
                key = (l, i["selector"])
                probed[key] = probed.get(key, 0) + 1
                self.run_probe(lambda: self.dwell_probe(page, nav, f, l, i, n),
                               self.result["dwell_probes"], i["selector"])
                last = self.result["dwell_probes"][-1] if self.result["dwell_probes"] else {}
                if last.get("selector") == i["selector"] and (
                        last.get("dom_changed") or last.get("class_changed")
                        or last.get("navigated")):
                    self.advanced.add(key)
                else:
                    self.advanced.discard(key)
            else:
                break

    def run_probe(self, fn, into, selector):
        try:
            into.append(fn())
        except Exception as e:
            self.result["probe_errors"].append(
                f"{selector}: {type(e).__name__}: {str(e).splitlines()[0][:200]}")

    # --- f. two hands ---

    def check_two_hands(self):
        context, page, col, nav = self.new_page(adapter=True, mode="all")
        self.two_nav = nav
        try:
            self.load(page)
            self.wait_connected(page)
            pair, steps = None, 0
            while True:
                items = [(f, l, i) for f, l, i in self.collect(page) if i["dwell"]]
                # Elements that changed the screen in the probes go last: a screen change
                # from the first click would hide the second target.
                changers = getattr(self, "advanced", set())
                items.sort(key=lambda t: (t[1], t[2]["selector"]) in changers)
                pair = self.separate_pair(items)
                if pair or steps >= 3 or not items:
                    break
                # One target (e.g. a Start button): click it with one hand and wait.
                steps += 1
                hand = self.next_hand()
                self.ctx.sender.set_hands({hand: self.to_unit(items[0][2]["cx"],
                                                              items[0][2]["cy"])})
                time.sleep(self.ctx.dwell_ms / 1000 + 0.8)
                self.ctx.sender.set_hands({})
                deadline = time.monotonic() + WAIT_FOR_TARGETS_S
                while time.monotonic() < deadline:
                    time.sleep(1.0)
                    if self.separate_pair([(f, l, i) for f, l, i in self.collect(page)
                                           if i["dwell"]]):
                        break
            if pair:
                self.two_hands_on(page, col, pair, steps)
            else:
                self.result["two_hands"] = {"status": "n/a",
                                            "why": "never two separate dwell targets on screen"}
        finally:
            context.close()

    @staticmethod
    def separate_pair(items):
        """Two dwell targets in the same frame, apart and not one inside the other."""
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                ia, ib = items[a][2], items[b][2]
                if items[a][1] != items[b][1]:
                    continue
                if abs(ia["cx"] - ib["cx"]) + abs(ia["cy"] - ib["cy"]) < 80:
                    continue
                if (ia["x"] <= ib["cx"] <= ia["x"] + ia["w"] and
                        ia["y"] <= ib["cy"] <= ia["y"] + ia["h"]) or \
                   (ib["x"] <= ia["cx"] <= ib["x"] + ib["w"] and
                        ib["y"] <= ia["cy"] <= ib["y"] + ib["h"]):
                    continue                          # one inside the other
                return items[a], items[b]
        return None

    def two_hands_on(self, page, col, pair, steps):
        before_shot = self.shot(page, "two-hands-before")
        before = self.states(page)
        navs_before, url_before = len(self.two_nav), page.url
        ha, hb = self.next_hand(), self.next_hand()
        (fa, la, ia), (fb, lb, ib) = pair
        self.ctx.sender.set_hands({ha: self.to_unit(ia["cx"], ia["cy"]),
                                   hb: self.to_unit(ib["cx"], ib["cy"])})
        time.sleep(self.ctx.dwell_ms / 1000 + 0.8)
        self.ctx.sender.set_hands({})
        time.sleep(0.8)
        navigated = len(self.two_nav) > navs_before or page.url != url_before
        results = []
        for f, info, hand in ((fa, ia, ha), (fb, ib, hb)):
            try:
                got = f.evaluate(FIRED_JS, [info["id"], before.get(f, {}).get("log", 0),
                                            ["click", "pointerdown", "pointerup"]])
            except Exception:
                got = {"fired": []}
            results.append({"selector": info["selector"], "fired": got["fired"],
                            "sent_down": self.sent(page, 100 + hand).get("pointerdown", 0)})
        both = sum(1 for r in results if r["fired"])
        if both < 2:                         # is the missed target still on screen?
            visible = {(l, i["selector"]) for f, l, i in self.collect(page) if i["hittable"]}
            for r, label in zip(results, (la, lb)):
                r["still_there"] = (label, r["selector"]) in visible
        self.result["two_hands"] = {
            "status": "unknown (page navigated)" if navigated and both < 2
                      else {2: "both", 1: "one", 0: "none"}[both],
            "targets": results, "navigated": navigated,
            "steps": steps,
            "before": before_shot, "after": self.shot(page, "two-hands-after"),
            "page_errors": col.page_errors}

    def run(self):
        print(f"[{self.index}] {self.name}", flush=True)
        steps = [("load without adapter", self.check_loading)]
        steps.append(("with adapter", self.check_with_adapter))
        steps.append(("two hands", self.check_two_hands))
        for label, step in steps:
            if label != steps[0][0] and self.result["loads"] is False:
                break
            t0 = time.monotonic()
            try:
                step()
            except Exception as e:
                self.result["probe_errors"].append(
                    f"{label}: {type(e).__name__}: {str(e).splitlines()[0][:300]}")
                traceback.print_exc()
            print(f"    {label}: {time.monotonic() - t0:.0f} s", flush=True)
        base, with_ = self.result["baseline"], self.result["adapter"]
        if with_:
            self.result["new_errors"] = (
                [f"console: {m}" for m in new_items(with_["console"], base.get("console", []))] +
                [f"page error: {m}" for m in new_items(with_["page"], base.get("page", []))] +
                [f"request: {m}" for m in new_items(with_["failed"], base.get("failed", []))])
        return self.result


# --- the report ---------------------------------------------------------------------------------

def summarise(r):
    elements = list(r["elements"].values())
    hittable = [e for e in elements if e["hittable"]]
    covered = [e for e in hittable if e["dwell"]]
    dwell = r["dwell_probes"]
    drags = r["drag_probes"]
    inner = [e for e in elements if e["frame"] != "main"]
    inner_probes = [p for p in dwell if p["frame"] != "main"]
    if not inner:
        iframe = "n/a"
    else:
        reached = [p for p in inner_probes if p["fired"]]
        iframe = (f"{len(inner)} found, click reached" if reached else
                  f"{len(inner)} found, " + ("click not reached" if inner_probes
                                             else "none dwell-clickable"))
    if drags:
        ok = sum(1 for d in drags if d["pointermove"] and d["pointerup"])
        ignored = sum(1 for d in drags if not d["pointermove"] and d.get("sent_move"))
        drag = f"{ok}/{len(drags)}" + (f" ({ignored} ignored by the game)" if ignored else "")
    else:
        drag = "n/a"
    th = r["two_hands"]
    return {
        "loads": "no" if r["loads"] is False else "yes" if r["loads"] else "?",
        "new_errors": len(r["new_errors"]),
        "interactive": len(elements),
        "covered": f"{len(covered)}/{len(hittable)}",
        "dwell": f"{sum(1 for p in dwell if p['reacted'])}/{len(dwell)}" if dwell else "n/a",
        "drag": drag, "iframe": iframe,
        "two_hands": th["status"] if th else "n/a",
    }


def corner_of(e):
    cx, cy = e["cx"] / VIEWPORT["width"], e["cy"] / VIEWPORT["height"]
    horiz = "left" if cx < CORNER_FRACTION else "right" if cx > 1 - CORNER_FRACTION else None
    vert = "top" if cy < CORNER_FRACTION else "bottom" if cy > 1 - CORNER_FRACTION else None
    return f"{vert}-{horiz}" if horiz and vert else None


def zone_for(e, pad=8):
    W, H = VIEWPORT["width"], VIEWPORT["height"]
    x0, y0 = max(e["x"] - pad, 0), max(e["y"] - pad, 0)
    x1, y1 = min(e["x"] + e["w"] + pad, W), min(e["y"] + e["h"] + pad, H)
    if x0 < 0.05 * W:
        x0 = 0
    if y0 < 0.05 * H:
        y0 = 0
    if x1 > 0.95 * W:
        x1 = W
    if y1 > 0.95 * H:
        y1 = H
    return {"x": round(x0 / W, 2), "y": round(y0 / H, 2),
            "w": round((x1 - x0) / W, 2), "h": round((y1 - y0) / H, 2)}


def recommendations(r):
    recs = []
    elements = list(r["elements"].values())
    for m in r["new_errors"]:
        recs.append(f"Adapter fix: the adapter adds an error: `{md_escape(m)}`.")
    for e in elements:
        if e["hittable"] and not e["dwell"]:
            reason = e["dwellReason"]
            where = f"`{md_escape(e['selector'])}` ({e['frame']}, {e['w']}x{e['h']} px)"
            if reason.startswith("drag"):
                recs.append(f"{where} looks draggable ({reason}), so dwell does not click it. "
                            "If it is a button, ask the game team for `cursor: pointer` or a "
                            "click listener; if it is a drag target, nothing to do.")
            elif e["frame"] != "main":
                recs.append(f"{where} is inside an iframe with a listener the adapter cannot "
                            "see (it does not run in iframes). Adapter fix: track listeners "
                            "in same-origin iframes; or game team: `cursor: pointer`.")
            else:
                recs.append(f"{where}: dwell would not click it ({reason}). Ask the game team "
                            "for `cursor: pointer` / `role=button`, or add the case to the "
                            "adapter's rules.")
    for e in elements:
        corner = corner_of(e)
        if corner and e["hittable"] and e["dwell"]:
            recs.append(f"`{md_escape(e['selector'])}` sits in the {corner} corner "
                        f"({e['w']}x{e['h']} px) and dwell would click it. If it is a "
                        "researcher control, block it: `blockedZones: "
                        f"[{json.dumps(zone_for(e))}]`, or ask for `data-hand-ignore`.")
    for p in r["dwell_probes"]:
        if not p["reacted"]:
            recs.append(f"Dwell on `{md_escape(p['selector'])}` gave no visible reaction. "
                        "Check its screenshots; it may need a longer press or a different "
                        "event (maybe a `data-hand-dwell` time, or an adapter rule).")
    for d in r["drag_probes"]:
        if d["pointermove"] and d["pointerup"]:
            continue
        if d.get("sent_move") and d.get("sent_up"):
            recs.append(f"Drag on `{md_escape(d['selector'])}`: the adapter sent pointermove and "
                        "pointerup, but no page listener ran: the game did not start a drag "
                        f"(after {d.get('attempts', 1)} tries; probably not the child's turn "
                        "yet). Check by hand; no adapter change indicated.")
        else:
            recs.append(f"Drag on `{md_escape(d['selector'])}`: pointermove/pointerup were not "
                        "even dispatched. Adapter fix needed.")
        if d["threw"] or d["page_errors"]:
            recs.append(f"Drag on `{md_escape(d['selector'])}` made a listener throw; see "
                        "the errors above.")
    th = r["two_hands"]
    if th and th["status"] in ("one", "none"):
        gone = [t for t in th["targets"] if not t["fired"] and not t.get("still_there", True)]
        if gone:
            recs.append("Two hands: the first press changed the screen, and "
                        f"`{md_escape(gone[0]['selector'])}` was gone before the second dwell "
                        "finished. The game is built for one player at a time: keep mode "
                        "\"first\".")
        elif all(t.get("sent_down") for t in th["targets"]):
            recs.append("Two hands: the adapter delivered both presses, but only "
                        f"{th['status']} reached the target's listeners: the first click "
                        "probably changed the screen. The game is built for one player at a "
                        "time: keep mode \"first\".")
        else:
            recs.append("Two hands: the adapter did not deliver both presses in mode \"all\". "
                        "Adapter fix needed.")
    return recs


def write_report(out, results, args):
    lines = ["# Hand adapter: check against the games", "",
             f"Run {datetime.datetime.now():%Y-%m-%d %H:%M}, dwell {args.dwell_ms} ms, "
             f"viewport {VIEWPORT['width']}x{VIEWPORT['height']}, identity mapping, "
             "adapter injected by Playwright. The game files were not changed. Screenshots "
             "are next to this file: keep them out of git.", "",
             "| Game | Loads | New errors | Interactive found | Covered by dwell | "
             "Dwell worked | Drag events reached | Iframe | Two hands |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        s = summarise(r)
        lines.append(f"| {md_escape(r['name'])} | {s['loads']} | {s['new_errors']} | "
                     f"{s['interactive']} | {s['covered']} | {s['dwell']} | {s['drag']} | "
                     f"{s['iframe']} | {s['two_hands']} |")
    lines += ["", "How to read it:", "",
              "- *Interactive found*: visible elements over 20 px with click, pointerdown or "
              "pointerup listeners, on every screen the probes reached.",
              "- *Covered by dwell*: of those not hidden under something else at their centre, "
              "how many a dwell would click.",
              "- *Dwell worked*: dwell probes where the page reacted (a listener on or around "
              "the element fired, the page navigated, or the DOM / classes changed clearly "
              "more than when idle).",
              "- *Drag events reached*: drag probes where pointermove and pointerup reached "
              "page listeners. It does not say whether the game accepted the move.",
              "- *Two hands*: two hands in mode \"all\" dwelling on two elements at the same "
              "time: did both reach the page?", ""]
    for r in results:
        lines += game_section(r)
    lines += ["## Recommended changes", ""]
    any_rec = False
    for r in results:
        recs = recommendations(r)
        if recs:
            any_rec = True
            lines += [f"### {md_escape(r['name'])}", ""] + [f"- {x}" for x in recs] + [""]
    if not any_rec:
        lines += ["Nothing found.", ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    (out / "results.json").write_text(json.dumps(
        [{**r, "elements": list(r["elements"].values())} for r in results],
        indent=1, default=str, ensure_ascii=False), encoding="utf-8")


def game_section(r):
    L = [f"## {md_escape(r['name'])}", ""]
    if r["circles"]:
        L.append(f'Set localStorage "{CIRCLES_KEY}" to {{"input":"mouse"}} before loading.')
        L.append("")
    if r["loads"] is False:
        return L + [f"Did not load: {md_escape(r['load_error'])}", ""]
    base = r["baseline"]
    L.append(f"Without the adapter: {len(base.get('console', []))} console errors, "
             f"{len(base.get('page', []))} page errors, {len(base.get('failed', []))} "
             "failed requests.")
    if r["new_errors"]:
        L += ["", "**New with the adapter:**", ""] + [f"- `{md_escape(m)}`"
                                                      for m in r["new_errors"]]
    else:
        L.append("With the adapter: no new errors.")
    for m in r["probe_errors"]:
        L.append(f"- check problem: {md_escape(m)}")
    for m in r["notes"]:
        L.append(f"- note: {md_escape(m)}")
    idle = r.get("idle")
    if idle:
        L.append(f"Idle DOM activity per probe window: {idle['mut']} changes, "
                 f"{idle['cls']} class changes.")
    page_level = r.get("page_level") or {}
    if page_level:
        L.append("Page-level click/pointer listeners (not tied to an element; they can hide "
                 "gestures such as a researcher long-press in a corner, check the game code): "
                 + ", ".join(f"{md_escape(k)} x{v}" for k, v in sorted(page_level.items())) + ".")
    elements = list(r["elements"].values())
    L += ["", f"**Interactive elements: {len(elements)}** "
          f"({r.get('initial_count', 0)} on the first screen)", ""]
    missed = [e for e in elements if e["hittable"] and not e["dwell"]]
    hidden = [e for e in elements if not e["hittable"]]
    if missed:
        L += ["Dwell would miss:", "", "| Element | Frame | Listeners | Size | Position | Why |",
              "|---|---|---|---|---|---|"]
        for e in missed:
            L.append(f"| `{md_escape(e['selector'])}` {md_escape(e['text'])} | {e['frame']} | "
                     f"{', '.join(e['types'])} | {e['w']}x{e['h']} | {e['x']},{e['y']} | "
                     f"{md_escape(e['dwellReason'])} |")
        L.append("")
    else:
        L += ["Dwell would miss: none.", ""]
    if hidden:
        L.append(f"Under another element at their centre (not counted): {len(hidden)}, e.g. "
                 + ", ".join(f"`{md_escape(e['selector'])}`" for e in hidden[:3]) + ".")
        L.append("")
    if r["dwell_probes"]:
        L += ["Dwell probes:", "", "| # | Element | Frame | Rule | Reacted | Signals | "
              "Screenshots |", "|---|---|---|---|---|---|---|"]
        for p in r["dwell_probes"]:
            sig = []
            if p["fired"]:
                sig.append("listener " + "+".join(p["fired"]))
            if p["navigated"]:
                sig.append("navigation")
            if p["dom_changed"]:
                sig.append(f"DOM {p['mutations']}")
            if p["class_changed"]:
                sig.append(f"class {p['class_changes']}")
            if p["threw"]:
                sig.append(f"{p['threw']} threw")
            L.append(f"| {p['n']} | `{md_escape(p['selector'])}` {md_escape(p['text'])} | "
                     f"{p['frame']} | {p['reason']} | {'yes' if p['reacted'] else 'no'} | "
                     f"{', '.join(sig) or '-'} | [before]({p['before']}) "
                     f"[after]({p['after']}) |")
        L.append("")
    if r["drag_probes"]:
        L += ["Drag probes (grab, 200 px, release):", "",
              "Listener calls on the page (sent by the adapter in brackets):", "",
              "| # | Element | Why | Tries | pointerdown | pointermove | pointerup | Threw | "
              "Screenshots |", "|---|---|---|---|---|---|---|---|---|"]
        for d in r["drag_probes"]:
            L.append(f"| {d['n']} | `{md_escape(d['selector'])}` | {d['why']} | "
                     f"{d.get('attempts', 1)} | {d['pointerdown']} | "
                     f"{d['pointermove']} ({d.get('sent_move', '?')}) | "
                     f"{d['pointerup']} ({d.get('sent_up', '?')}) | "
                     f"{d['threw'] + len(d['page_errors'])} | [before]({d['before']}) "
                     f"[after]({d['after']}) |")
        L.append("")
    th = r["two_hands"]
    if th:
        if th["status"] == "n/a":
            L.append(f"Two hands: n/a ({th['why']}).")
        else:
            via = f" (after {th['steps']} dwell click(s) to reach that screen)" \
                if th.get("steps") else ""
            L.append(f"Two hands (mode \"all\"){via}: {th['status']} reached the page: " +
                     "; ".join(f"`{md_escape(t['selector'])}` "
                               f"{'+'.join(t['fired']) or 'nothing'} (adapter "
                               f"{'delivered' if t.get('sent_down') else 'did not deliver'} "
                               "the press)" for t in th["targets"])
                     + f". [before]({th['before']}) [after]({th['after']})")
    L.append("")
    return L


# --- main --------------------------------------------------------------------------------------

class Checker:
    def __init__(self, args):
        self.dwell_ms = args.dwell_ms
        self.out = Path(args.out) if args.out else (
            ADAPTER_DIR / "reports" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the games with the hand adapter")
    parser.add_argument("--games", required=True, metavar="PATH", help="folder with the .html games")
    parser.add_argument("--only", metavar="NAME", help="only games whose file name contains this")
    parser.add_argument("--headed", action="store_true", help="show the browser")
    parser.add_argument("--out", metavar="DIR", help="output folder (default adapter/reports/<time>)")
    parser.add_argument("--dwell-ms", type=int, default=400, help="dwell time (default 400)")
    args = parser.parse_args(argv)

    games_dir = Path(args.games)
    if not games_dir.is_dir():
        print(f"--games: {games_dir} is not a folder.", file=sys.stderr)
        return 1
    games = sorted(p for p in games_dir.iterdir() if p.suffix.lower() in (".html", ".htm"))
    if args.only:
        games = [p for p in games if args.only.lower() in p.name.lower()]
    if not games:
        print("No .html games found.", file=sys.stderr)
        return 1
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is missing: pip install -r adapter/requirements-test.txt and "
              "python -m playwright install chromium", file=sys.stderr)
        return 1

    ctx = Checker(args)
    ctx.out.mkdir(parents=True, exist_ok=True)
    handler = make_games_handler(games_dir, inject=False)   # Playwright injects instead
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
    ctx.base = f"http://127.0.0.1:{httpd.server_address[1]}"
    ctx.sender = ScriptedSender("127.0.0.1", 0).start()
    results = []
    try:
        with sync_playwright() as pw:
            ctx.browser = pw.chromium.launch(
                headless=not args.headed,
                args=["--autoplay-policy=no-user-gesture-required"])
            for i, path in enumerate(games, 1):
                check = GameCheck(ctx, i, path)
                try:
                    results.append(check.run())
                except Exception as e:                       # never stop the others
                    check.result["probe_errors"].append(f"{type(e).__name__}: {e}")
                    results.append(check.result)
                write_report(ctx.out, results, args)         # keep what we have so far
            ctx.browser.close()
    finally:
        ctx.sender.stop()
        httpd.shutdown()
        httpd.server_close()
    write_report(ctx.out, results, args)
    print(f"Report: {ctx.out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
