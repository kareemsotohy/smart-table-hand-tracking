/*
 * hand-adapter.js - lets touch games run on the smart table's hand tracker.
 *
 * Add one script tag to a game page:
 *
 *     <script src="hand-adapter.js"></script>
 *
 * The adapter connects to the hand tracker's WebSocket (docs/message-format.md),
 * shows a dot for every hand, and turns hands into the pointer events a finger
 * on a tablet would produce (pointerType "touch"), so a game that works with
 * touch works without changes. See adapter/README.md for the options.
 *
 * Plain ES2020, no dependencies, no network access except the WebSocket URL.
 * Works from file:// pages too. Put it first in <head> so it can see which
 * elements get click/pointer listeners (detectListeners).
 *
 * Calibration (HandAdapter.calibrate(), ?calibrate, or Ctrl+Alt+C): the operator
 * holds a finger on 4 corner markers; a homography maps camera points to the
 * screen from then on. Stored in localStorage ("handAdapter.calibration.v1").
 */
(function () {
  "use strict";

  // Only the top window runs the adapter; it reaches into same-origin iframes
  // itself. Injected into every frame (e.g. by Playwright) it would otherwise
  // start once per frame.
  if (window !== window.top) return;

  if (window.HandAdapter) {
    console.warn("[hand-adapter] loaded twice; the second copy does nothing.");
    return;
  }

  const SCRIPT = document.currentScript;   // our <script> tag, for data-* options
  const TAG = "[hand-adapter]";
  const POINTER_ID_BASE = 100;             // pointerId = 100 + hand id
  const SPENT_CLEAR_MS = 250;              // after a dwell click: away this long to re-arm
  const MOVE_MIN_PX = 0.5;                 // smaller moves send no pointermove
  const BACKOFF_START_MS = 500;
  const BACKOFF_MAX_MS = 5000;
  const KNOWN_EVENTS = ["select", "grab", "release", "hold_start", "hold_cancel"];
  const CLICKABLE = "button, a[href], [role=button], input[type=button], " +
                    "input[type=submit], summary, label";
  const DOT_COLORS = ["#22c55e", "#3b82f6", "#f97316", "#e11d48",
                      "#a855f7", "#eab308", "#14b8a6", "#ec4899"];

  // --- configuration -------------------------------------------------------

  const DEFAULTS = Object.freeze({
    url: "ws://localhost:8765",
    mode: "first",            // "first": the first hand controls the page; "all": every hand
    tap: "dwell",             // "dwell": click after resting on a clickable; "select": tracker's select
    dwellMs: 700,             // resting time for a dwell click (starting value, to be tuned)
    dwellLeaveGraceMs: 150,   // the hand may leave the element this long without restarting
    selectHoldMs: 1000,       // select mode: how long the ring takes to fill after hold_start
    tapPressMs: 50,           // time between pointerdown and pointerup of a tap
    clickSlopPx: 24,          // a press that moved further gives no click
    lostGraceMs: 500,         // a hand missing this long is lost (a pressed one is cancelled)
    staleMs: 1000,            // no message this long: all hands lost, badge "tracker silent"
    requireStart: true,       // show "Click or press a key to start" first
    showDots: true,
    showBadge: true,
    blockedZones: [],         // [{x, y, w, h}] in 0-1 screen coordinates: no events there
    mirrorX: false,           // development aid: a laptop webcam that faces the user
    detectListeners: true,    // elements with click/pointerdown/pointerup listeners are clickable
    calibInsetPct: 5,         // calibration markers: distance from the screen edges, %
    calibHoldMs: 1500,        // calibration: how long the finger must rest on a marker
    calibMaxSpread: 0.02,     // calibration: more movement (camera units) restarts the sampling
  });

  const isMs = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0;
  const isBool = (v) => typeof v === "boolean";
  const isUnit = (v) => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1;

  const RULES = {
    url: [(v) => typeof v === "string" && /^wss?:\/\/\S+$/.test(v), "a ws:// or wss:// URL"],
    mode: [(v) => ["first", "all", "movement"].includes(v), '"first", "all" or "movement"'],
    tap: [(v) => v === "dwell" || v === "select", '"dwell" or "select"'],
    dwellMs: [isMs, "milliseconds, 0 or more"],
    dwellLeaveGraceMs: [isMs, "milliseconds, 0 or more"],
    selectHoldMs: [(v) => isMs(v) && v > 0, "milliseconds, more than 0"],
    tapPressMs: [isMs, "milliseconds, 0 or more"],
    clickSlopPx: [isMs, "pixels, 0 or more"],
    lostGraceMs: [isMs, "milliseconds, 0 or more"],
    staleMs: [(v) => isMs(v) && v > 0, "milliseconds, more than 0"],
    requireStart: [isBool, "true or false"],
    showDots: [isBool, "true or false"],
    showBadge: [isBool, "true or false"],
    blockedZones: [(v) => Array.isArray(v) && v.every((z) =>
      z && isUnit(z.x) && isUnit(z.y) && isUnit(z.w) && isUnit(z.h)),
      "a list of {x, y, w, h} rectangles with values from 0 to 1"],
    mirrorX: [isBool, "true or false"],
    detectListeners: [isBool, "true or false"],
    calibInsetPct: [(v) => isMs(v) && v <= 45, "a percentage from 0 to 45"],
    calibHoldMs: [(v) => isMs(v) && v > 0, "milliseconds, more than 0"],
    calibMaxSpread: [(v) => isUnit(v) && v > 0, "a number above 0, at most 1"],
  };

  const config = Object.assign({}, DEFAULTS);

  /** Merge options into config; bad or unknown values are ignored with a warning. */
  function applyOptions(options, source) {
    if (!options || typeof options !== "object") return;
    for (const [key, value] of Object.entries(options)) {
      const rule = RULES[key];
      if (!rule) {
        console.warn(`${TAG} unknown option "${key}" (${source}) ignored.`);
      } else if (!rule[0](value)) {
        console.warn(`${TAG} option "${key}" must be ${rule[1]}, got ${JSON.stringify(value)} ` +
                     `(${source}); keeping ${JSON.stringify(config[key])}.`);
      } else {
        config[key] = Array.isArray(value) ? value.map((z) => Object.assign({}, z)) : value;
      }
    }
  }

  /** data-dwell-ms="700" etc. on our script tag, converted by the default's type. */
  function dataOptions() {
    const out = {};
    if (!SCRIPT) return out;
    for (const [key, text] of Object.entries(SCRIPT.dataset)) {
      const def = DEFAULTS[key];
      if (typeof def === "number") out[key] = text.trim() === "" ? NaN : Number(text);
      else if (typeof def === "boolean") out[key] = text === "" || text === "true" ? true
        : text === "false" ? false : text;
      else if (Array.isArray(def)) {
        try { out[key] = JSON.parse(text); } catch (e) { out[key] = text; }
      } else out[key] = text;
    }
    return out;
  }

  applyOptions(window.HandAdapterConfig, "window.HandAdapterConfig");
  applyOptions(dataOptions(), "data-* attribute");

  // --- which elements have click / pointer listeners --------------------------
  // addEventListener is wrapped from the moment this script runs, so it only
  // sees listeners added after that: load the script first in <head>.

  const LISTENED = new Set(["click", "pointerdown", "pointerup"]);
  const listenerSets = new WeakMap();      // element -> Map(type -> Set(listener))
  const nativeAdd = EventTarget.prototype.addEventListener;
  const nativeRemove = EventTarget.prototype.removeEventListener;

  function trackingAdd(type, listener, options) {
    if (listener && LISTENED.has(type) && this && this.nodeType === 1) {
      let types = listenerSets.get(this);
      if (!types) listenerSets.set(this, (types = new Map()));
      if (!types.has(type)) types.set(type, new Set());
      types.get(type).add(listener);
    }
    return nativeAdd.call(this, type, listener, options);
  }

  function trackingRemove(type, listener, options) {
    const types = this && listenerSets.get(this);
    if (types && types.has(type)) types.get(type).delete(listener);
    return nativeRemove.call(this, type, listener, options);
  }

  function trackListeners(on) {
    const proto = EventTarget.prototype;
    if (on && proto.addEventListener === nativeAdd) {
      proto.addEventListener = trackingAdd;
      proto.removeEventListener = trackingRemove;
    } else if (!on && proto.addEventListener === trackingAdd) {
      proto.addEventListener = nativeAdd;
      proto.removeEventListener = nativeRemove;
    }
  }

  /** The listener types an element has: added ones and inline onclick etc. */
  function listenedTypes(el) {
    const out = new Set();
    const types = listenerSets.get(el);
    if (types) for (const [type, set] of types) if (set.size) out.add(type);
    for (const type of LISTENED) if (typeof el["on" + type] === "function") out.add(type);
    return out;
  }

  if (config.detectListeners) trackListeners(true);

  // --- state ---------------------------------------------------------------

  let running = false;
  let userStarted = false;      // a real (trusted) pointerdown, click or keydown happened
  let socket = null;
  let reconnectTimer = null;
  let backoffMs = BACKOFF_START_MS;
  let status = "stopped";       // connecting, connected, reconnecting, silent, stopped
  let lastMessageAt = 0;
  let latestFrame = null;       // {hands, receivedAt}, applied once per animation frame
  let rafId = null;
  let transform = null;         // setTransform(fn): {x, y} -> {x, y}, 0-1; overrides calibration
  let calibration = null;       // {camera, screen, ..., matrix}: see makeCalibration()
  let calib = null;             // calibration in progress: {mode: "corners" | "test", ...}
  let urlCalibrationDone = false;
  let handOrder = 0;            // increases for every new hand: "earliest appearing"
  let downOrder = 0;            // increases for every press: "oldest active pointer"
  const hands = new Map();      // hand id -> Hand
  const pointersById = new Map(); // pointerId -> Pointer (for the capture patches)
  const listeners = { hands: new Set(), event: new Set(), status: new Set() };
  const warnedOnce = new Set();
  const timers = new Set();

  /** Synthetic events are allowed: a real interaction happened, or none is required. */
  const started = () => userStarted || !config.requireStart;

  function warnOnce(key, message) {
    if (warnedOnce.has(key)) return;
    warnedOnce.add(key);
    console.warn(`${TAG} ${message}`);
  }

  function later(fn, ms) {
    const id = setTimeout(() => { timers.delete(id); fn(); }, ms);
    timers.add(id);
  }

  function emit(name, value) {
    for (const fn of listeners[name]) {
      try { fn(value); } catch (e) { console.warn(`${TAG} "${name}" listener failed:`, e); }
    }
  }

  function setStatus(next) {
    if (status === next) return;
    status = next;
    updateBadge();
    emit("status", status);
  }

  // --- coordinates ---------------------------------------------------------

  const clamp01 = (v) => Math.min(1, Math.max(0, v));

  const OFF_TABLE_MARGIN = 0.02;   // mapped further outside 0-1 than this: off the table

  /** Camera point (0-1, unmirrored) -> screen point (0-1), and whether it is off the table.
   *  setTransform's function wins over the calibration; mirrorX is ignored when calibrated
   *  (the calibration already contains the camera's orientation). */
  function toScreen(cx, cy) {
    let p = { x: config.mirrorX ? 1 - cx : cx, y: cy };
    if (!transform && calibration) {
      p = applyHomography(calibration.matrix, cx, cy);
    } else if (transform) {
      try {
        const t = transform({ x: p.x, y: p.y });
        if (t && Number.isFinite(t.x) && Number.isFinite(t.y)) p = t;
        else warnOnce("transform-bad", "setTransform function returned no {x, y}; ignored.");
      } catch (e) {
        warnOnce("transform-error", `setTransform function failed (${e}); ignored.`);
      }
    }
    const m = config.mode === "movement" ? 0 : OFF_TABLE_MARGIN;
    const off = !(p.x >= -m && p.x <= 1 + m && p.y >= -m && p.y <= 1 + m);
    return { x: clamp01(p.x), y: clamp01(p.y), off };
  }

  // --- calibration math ------------------------------------------------------------

  /** Solve A x = b (n x n) with partial pivoting. null if singular. */
  function solveLinear(A, b) {
    const n = b.length;
    const M = A.map((row, i) => row.concat([b[i]]));
    for (let c = 0; c < n; c++) {
      let best = c;
      for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[best][c])) best = r;
      if (Math.abs(M[best][c]) < 1e-12) return null;
      [M[c], M[best]] = [M[best], M[c]];
      for (let r = 0; r < n; r++) {
        if (r === c) continue;
        const f = M[r][c] / M[c][c];
        for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k];
      }
    }
    return M.map((row, i) => row[n] / row[i]);
  }

  /** 3x3 homography (row-major, h[8] = 1) mapping 4 src points onto 4 dst points. */
  function homography(src, dst) {
    const A = [], b = [];
    for (let i = 0; i < 4; i++) {
      const { x: u, y: v } = src[i], { x, y } = dst[i];
      A.push([u, v, 1, 0, 0, 0, -u * x, -v * x]); b.push(x);
      A.push([0, 0, 0, u, v, 1, -u * y, -v * y]); b.push(y);
    }
    const h = solveLinear(A, b);
    return h && h.every(Number.isFinite) ? h.concat([1]) : null;
  }

  function applyHomography(m, u, v) {
    const w = m[6] * u + m[7] * v + m[8];
    return { x: (m[0] * u + m[1] * v + m[2]) / w, y: (m[3] * u + m[4] * v + m[5]) / w };
  }

  const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);

  /** Why 4 points (in corner order) can't be a calibration, or null if they can. */
  function quadProblem(pts) {
    for (let i = 0; i < 4; i++) {
      for (let j = i + 1; j < 4; j++) {
        for (let k = j + 1; k < 4; k++) {
          if (Math.abs(cross(pts[i], pts[j], pts[k])) < 0.002) {
            return "three of the points are (almost) in one line";
          }
        }
      }
    }
    const turns = [0, 1, 2, 3].map((i) => cross(pts[i], pts[(i + 1) % 4], pts[(i + 2) % 4]));
    if (!(turns.every((t) => t > 0) || turns.every((t) => t < 0))) {
      return "the points are crossed or not in the order top-left, top-right, " +
             "bottom-right, bottom-left";
    }
    return null;
  }

  function inBlockedZone(x, y) {
    return config.blockedZones.some((z) => x >= z.x && x <= z.x + z.w && y >= z.y && y <= z.y + z.h);
  }

  // --- hands and pointers --------------------------------------------------

  /*
   * Hand: {id, order, x, y (screen 0-1), px, py (CSS pixels), lastSeen, pointer}
   * Pointer (only for hands that control the page):
   *   {id, hand, pressed, downOrder, downTarget, downPx, downPy, lastPx, lastPy,
   *    over (element the pointer is over while pressed), capture, tapping,
   *    dwell {root, start, awayAt}, spent {root, leftAt}, holdStart}
   */
  function getHand(id) {
    let hand = hands.get(id);
    if (!hand) {
      hand = { id, order: handOrder++, cx: 0, cy: 0, x: 0, y: 0, px: 0, py: 0, off: false,
               lastSeen: 0, pointer: null };
      hands.set(id, hand);
    }
    return hand;
  }

  // In desk mode a resting hand cannot acquire control just by appearing.
  // Keep ownership through short tracking gaps. Release on exit or expiry.
  let owner = null;
  function updateOwner(hand) {
    if (config.mode !== "movement") return;
    if (hand.off || calib || !started()) {
      if (owner === hand) owner = null;
      hand.anchor = null;
      return;
    }
    if (!hand.anchor || owner) {
      hand.anchor = { x: hand.x, y: hand.y };
      return;
    }
    if (Math.hypot(hand.x - hand.anchor.x, hand.y - hand.anchor.y) >= 0.05) {
      owner = hand;
    }
  }

  function placeHand(hand, cx, cy, now, frame = false) {
    hand.cx = clamp01(cx);               // camera position, for calibration
    hand.cy = clamp01(cy);
    const p = toScreen(hand.cx, hand.cy);
    hand.off = p.off;
    hand.x = p.x;
    hand.y = p.y;
    hand.px = p.x * window.innerWidth;
    hand.py = p.y * window.innerHeight;
    hand.lastSeen = now;
    if (frame) updateOwner(hand);
  }

  /** Is this hand allowed to send events? Never when off the table; in mode "first"
   *  only the earliest remaining hand on the table. */
  function controls(hand) {
    if (hand.off) return false;
    if (config.mode === "movement") return owner === hand;
    if (config.mode === "all") return true;
    let first = null;
    for (const h of hands.values()) if (!h.off && (!first || h.order < first.order)) first = h;
    return first === hand;
  }

  /** The earliest hand, on the table or not (calibration uses it). */
  function firstHand() {
    let first = null;
    for (const h of hands.values()) if (!first || h.order < first.order) first = h;
    return first;
  }

  function pointerOf(hand) {
    if (!hand.pointer) {
      hand.pointer = {
        id: POINTER_ID_BASE + hand.id, hand, pressed: false, downOrder: 0,
        downTarget: null, downPx: 0, downPy: 0, lastPx: 0, lastPy: 0, over: null,
        capture: null, tapping: false,
        dwell: { root: null, start: 0, awayAt: null }, spent: { root: null, leftAt: null },
        holdStart: null,
      };
      pointersById.set(hand.pointer.id, hand.pointer);
    }
    return hand.pointer;
  }

  function dropHand(hand) {
    if (hand.pointer) {
      if (hand.pointer.pressed) cancelPress(hand.pointer);
      pointersById.delete(hand.pointer.id);
    }
    if (owner === hand) owner = null;
    hands.delete(hand.id);
  }

  function isPrimary(pointer) {
    let oldest = null;
    for (const p of pointersById.values()) {
      if (p.pressed && (!oldest || p.downOrder < oldest.downOrder)) oldest = p;
    }
    return !oldest || oldest === pointer;
  }

  // --- hit testing ---------------------------------------------------------

  /** Offset of a window's viewport inside the top window, through iframes. */
  function frameOffset(win) {
    let x = 0, y = 0;
    while (win && win !== window) {
      const frame = win.frameElement;
      if (!frame) break;
      const r = frame.getBoundingClientRect();
      const s = frame.ownerDocument.defaultView.getComputedStyle(frame);
      x += r.left + frame.clientLeft + parseFloat(s.paddingLeft || 0);
      y += r.top + frame.clientTop + parseFloat(s.paddingTop || 0);
      win = frame.ownerDocument.defaultView;
    }
    return { x, y };
  }

  /** The element at top-level pixel (px, py), descending into same-origin iframes.
   *  Returns {el, x, y, win} with x, y in that element's window, or null. */
  function hitTest(px, py) {
    let doc = document, x = px, y = py;
    for (let depth = 0; depth < 10; depth++) {
      const el = doc.elementsFromPoint(x, y).find((e) => e !== overlay.host);
      if (!el) return null;
      if (el.tagName !== "IFRAME") return { el, x, y, win: doc.defaultView };
      let inner = null;
      try { inner = el.contentDocument; } catch (e) { inner = null; }
      if (!inner || !inner.defaultView) {
        warnOnce("cross-origin", "a cross-origin iframe is under a hand; no events can be " +
                 "sent into it.");
        return null;
      }
      const r = el.getBoundingClientRect();
      const s = doc.defaultView.getComputedStyle(el);
      x -= r.left + el.clientLeft + parseFloat(s.paddingLeft || 0);
      y -= r.top + el.clientTop + parseFloat(s.paddingTop || 0);
      patchCapture(inner.defaultView);
      doc = inner;
    }
    return null;
  }

  /** The element in a given window plus local coordinates for a top-level pixel. */
  function localPoint(el, px, py) {
    const win = el.ownerDocument.defaultView;
    const off = frameOffset(win);
    return { el, x: px - off.x, y: py - off.y, win };
  }

  // --- dispatching -----------------------------------------------------------

  /** Elements from el up to its document's root element, innermost first. */
  function ancestors(el) {
    const out = [];
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) out.push(n);
    return out;
  }

  function fire(type, target, pointer, at, extra) {
    if (!target || !target.isConnected) return true;
    const win = target.ownerDocument.defaultView;
    const pressed = pointer.pressed;
    const init = Object.assign({
      bubbles: true, cancelable: true, composed: true, view: win,
      clientX: at.x, clientY: at.y,
      screenX: window.screenX + at.topX, screenY: window.screenY + at.topY,
      pointerId: pointer.id, pointerType: "touch",
      isPrimary: pressed || pointer.primaryAtEnd === undefined ? isPrimary(pointer)
        : pointer.primaryAtEnd,
      width: 1, height: 1, pressure: pressed ? 0.5 : 0,
      button: -1, buttons: pressed ? 1 : 0,
    }, extra || {});
    const Ctor = win.PointerEvent || PointerEvent;
    return target.dispatchEvent(new Ctor(type, init));
  }

  /** pointerenter / pointerleave: like a browser, one non-bubbling event per element. */
  function fireBoundary(type, elements, pointer, at) {
    for (const el of elements) fire(type, el, pointer, at, { bubbles: false, cancelable: false });
  }

  function pointAt(hit, px, py) {
    return { x: hit.x, y: hit.y, topX: px, topY: py };
  }

  /** Move the pressed pointer's "over" element, with out/leave/over/enter events. */
  function changeOver(pointer, el, at) {
    const old = pointer.over;
    if (old === el) return;
    const oldChain = old ? ancestors(old) : [];
    const newChain = el ? ancestors(el) : [];
    if (old) {
      fire("pointerout", old, pointer, at);
      fireBoundary("pointerleave", oldChain.filter((n) => !newChain.includes(n)), pointer, at);
    }
    pointer.over = el;
    if (el) {
      fire("pointerover", el, pointer, at);
      fireBoundary("pointerenter", newChain.filter((n) => !oldChain.includes(n)).reverse(),
                   pointer, at);
    }
  }

  // Pointer capture emulation: browsers refuse setPointerCapture for pointer ids
  // they did not create, so for our ids we only remember the target.
  const patched = new Map();   // window -> original functions

  function patchCapture(win) {
    if (patched.has(win) || !running) return;
    const proto = win.Element && win.Element.prototype;
    if (!proto) return;
    const orig = {
      set: proto.setPointerCapture, release: proto.releasePointerCapture,
      has: proto.hasPointerCapture,
    };
    patched.set(win, orig);
    proto.setPointerCapture = function (id) {
      const p = pointersById.get(id);
      if (!p) return orig.set.call(this, id);
      if (p.pressed) setCapture(p, this);
    };
    proto.releasePointerCapture = function (id) {
      const p = pointersById.get(id);
      if (!p) return orig.release.call(this, id);
      if (p.capture === this) setCapture(p, null);
    };
    proto.hasPointerCapture = function (id) {
      const p = pointersById.get(id);
      if (!p) return orig.has.call(this, id);
      return p.capture === this;
    };
  }

  function unpatchAll() {
    for (const [win, orig] of patched) {
      try {
        const proto = win.Element.prototype;
        proto.setPointerCapture = orig.set;
        proto.releasePointerCapture = orig.release;
        proto.hasPointerCapture = orig.has;
      } catch (e) { /* the iframe is gone */ }
    }
    patched.clear();
  }

  function setCapture(pointer, el) {
    const old = pointer.capture;
    if (old === el) return;
    pointer.capture = el;
    const at = { x: 0, y: 0, topX: pointer.lastPx, topY: pointer.lastPy };
    if (old) {
      const p = localPoint(old, pointer.lastPx, pointer.lastPy);
      fire("lostpointercapture", old, pointer, { x: p.x, y: p.y, topX: at.topX, topY: at.topY },
           { cancelable: false });
    }
    if (el) {
      const p = localPoint(el, pointer.lastPx, pointer.lastPy);
      fire("gotpointercapture", el, pointer, { x: p.x, y: p.y, topX: at.topX, topY: at.topY },
           { cancelable: false });
    }
  }

  /** Where events for this pointer go at (px, py): the capture target or the hit element. */
  function targetAt(pointer, px, py) {
    if (pointer.capture && pointer.capture.isConnected) return localPoint(pointer.capture, px, py);
    return hitTest(px, py);
  }

  function pressDown(pointer, px, py) {
    const hit = hitTest(px, py);
    if (!hit) return false;
    const at = pointAt(hit, px, py);
    pointer.pressed = true;
    pointer.downOrder = downOrder++;
    pointer.primaryAtEnd = undefined;
    pointer.downTarget = hit.el;
    pointer.downPx = pointer.lastPx = px;
    pointer.downPy = pointer.lastPy = py;
    pointer.capture = null;
    changeOver(pointer, hit.el, at);
    fire("pointerdown", hit.el, pointer, at, { button: 0, buttons: 1, pressure: 0.5 });
    return true;
  }

  function pressMove(pointer, px, py) {
    if (!pointer.pressed) return;
    if (Math.hypot(px - pointer.lastPx, py - pointer.lastPy) < MOVE_MIN_PX) return;
    const hit = targetAt(pointer, px, py);
    pointer.lastPx = px;
    pointer.lastPy = py;
    if (!hit) return;
    const at = pointAt(hit, px, py);
    if (!pointer.capture) changeOver(pointer, hit.el, at);
    fire("pointermove", hit.el, pointer, at);
  }

  function pressUp(pointer, px, py) {
    if (!pointer.pressed) return;
    pressMove(pointer, px, py);
    const hit = targetAt(pointer, px, py) || (pointer.over && localPoint(pointer.over, px, py));
    pointer.primaryAtEnd = isPrimary(pointer);
    pointer.pressed = false;
    const at = hit ? pointAt(hit, px, py) : { x: px, y: py, topX: px, topY: py };
    const upTarget = hit ? hit.el : null;
    if (upTarget) fire("pointerup", upTarget, pointer, at, { button: 0, buttons: 0, pressure: 0 });
    if (pointer.capture) setCapture(pointer, null);
    changeOver(pointer, null, at);
    const moved = Math.hypot(px - pointer.downPx, py - pointer.downPy);
    if (upTarget && moved <= config.clickSlopPx) {
      const target = commonAncestor(pointer.downTarget, upTarget);
      if (target) {
        const p = localPoint(target, px, py);
        fire("click", target, pointer, pointAt(p, px, py),
             { button: 0, buttons: 0, pressure: 0, detail: 1 });
      }
    }
    pointer.downTarget = null;
  }

  function cancelPress(pointer) {
    if (!pointer.pressed) return;
    const target = pointer.capture || pointer.over || pointer.downTarget;
    const p = target ? localPoint(target, pointer.lastPx, pointer.lastPy) : null;
    const at = p ? pointAt(p, pointer.lastPx, pointer.lastPy)
      : { x: 0, y: 0, topX: pointer.lastPx, topY: pointer.lastPy };
    pointer.primaryAtEnd = isPrimary(pointer);
    pointer.pressed = false;
    pointer.tapping = false;
    if (target) fire("pointercancel", target, pointer, at, { cancelable: false, pressure: 0 });
    if (pointer.capture) setCapture(pointer, null);
    changeOver(pointer, null, at);
    pointer.downTarget = null;
  }

  function commonAncestor(a, b) {
    if (!a || !b || a.ownerDocument !== b.ownerDocument) return null;
    const chain = new Set(ancestors(a));
    for (let n = b; n; n = n.parentElement) if (chain.has(n)) return n;
    return null;
  }

  /** A tap: down, wait tapPressMs, up (with click) at the same point. */
  function tap(pointer, px, py) {
    if (pointer.pressed || inBlockedZone(px / window.innerWidth, py / window.innerHeight)) return;
    if (!pressDown(pointer, px, py)) return;
    pointer.tapping = true;
    later(() => {
      if (!pointer.tapping) return;      // cancelled meanwhile
      pointer.tapping = false;
      pressUp(pointer, px, py);
    }, config.tapPressMs);
  }

  // --- dwell ---------------------------------------------------------------

  function cursorOf(el) {
    return el.ownerDocument.defaultView.getComputedStyle(el).cursor;
  }

  const isDragCursor = (c) => c === "grab" || c === "grabbing";

  /** Looks like something to drag, not to click: a grab cursor, or a pointerdown
   *  listener without a click listener on an element with touch-action: none. */
  function dragLike(el, types) {
    if (isDragCursor(cursorOf(el))) return true;
    if (!types.has("pointerdown") || types.has("click")) return false;
    return el.ownerDocument.defaultView.getComputedStyle(el).touchAction === "none";
  }

  /** The nearest element with a click/pointer listener, below <body>, or null. */
  function listenerRoot(el) {
    const doc = el.ownerDocument;
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (n === doc.body || n === doc.documentElement) return null;
      const types = listenedTypes(n);
      if (types.size) return dragLike(n, types) ? { root: null, reason: "drag-like listener" }
        : { root: n, reason: "listener" };
    }
    return null;
  }

  /** What a dwell click at element el would do: {root, reason}. root is null when it
   *  would not click; reason says why (cursor, tag, listener, ignored, drag-only, ...). */
  function classify(el) {
    if (!el || el.nodeType !== 1) return { root: null, reason: "no element" };
    if (el.closest("[data-hand-ignore]")) return { root: null, reason: "data-hand-ignore" };
    const cursor = cursorOf(el);
    if (isDragCursor(cursor)) return { root: null, reason: "drag-only (cursor " + cursor + ")" };
    let root = null, reason = null;
    if (cursor === "pointer") {
      root = el;
      while (root.parentElement && cursorOf(root.parentElement) === "pointer") {
        root = root.parentElement;
      }
      const semantic = el.closest(CLICKABLE);    // keep a button inside a pointer area
      if (semantic && root.contains(semantic)) root = semantic;
      reason = "cursor";
    } else {
      root = el.closest(CLICKABLE);
      if (root) reason = "tag";
    }
    if (!root && config.detectListeners) {
      const found = listenerRoot(el);
      if (found) ({ root, reason } = found);
    }
    if (!root) return { root: null, reason: reason || "not clickable" };
    if (root.closest("[data-hand-ignore]")) return { root: null, reason: "data-hand-ignore" };
    if (root.disabled) return { root: null, reason: "disabled" };
    return { root, reason };
  }

  /** The element a dwell click would go to, or null. */
  function clickableRoot(el) {
    return classify(el).root;
  }

  function dwellTimeFor(root) {
    const holder = root.closest("[data-hand-dwell]");
    if (holder) {
      const ms = Number(holder.getAttribute("data-hand-dwell"));
      if (isMs(ms)) return ms;
      warnOnce("dwell-attr:" + holder.getAttribute("data-hand-dwell"),
               `data-hand-dwell="${holder.getAttribute("data-hand-dwell")}" is not a number of ms.`);
    }
    return config.dwellMs;
  }

  /** One animation frame of dwell for a controlling hand. Returns ring progress 0-1 or null. */
  function updateDwell(pointer, now) {
    const d = pointer.dwell, spent = pointer.spent, hand = pointer.hand;
    if (pointer.pressed || inBlockedZone(hand.x, hand.y)) {
      d.root = null;
      return null;
    }
    const hit = hitTest(hand.px, hand.py);
    const root = hit ? clickableRoot(hit.el) : null;

    if (spent.root) {                    // after a click: re-arm once the hand has left
      if (root === spent.root) spent.leftAt = null;
      else if (spent.leftAt === null) spent.leftAt = now;
      else if (now - spent.leftAt >= SPENT_CLEAR_MS) spent.root = null;
    }

    if (d.root && root === d.root) d.awayAt = null;
    else if (d.root) {
      if (d.awayAt === null) d.awayAt = now;
      if (now - d.awayAt > config.dwellLeaveGraceMs) d.root = null;
    }
    if (!d.root && root && root !== spent.root) {
      d.root = root;
      d.start = now;
      d.awayAt = null;
    }
    if (!d.root || d.awayAt !== null) return null;

    const need = dwellTimeFor(d.root);
    const progress = need > 0 ? (now - d.start) / need : 1;
    if (progress < 1) return progress;
    spent.root = d.root;
    spent.leftAt = null;
    d.root = null;
    tap(pointer, hand.px, hand.py);
    return null;
  }

  // --- messages --------------------------------------------------------------

  function onMessage(text) {
    lastMessageAt = performance.now();
    if (status !== "connected") setStatus("connected");
    let msg;
    try {
      msg = JSON.parse(text);
    } catch (e) {
      warnOnce("bad-json", "ignored a message that is not valid JSON.");
      return;
    }
    if (!msg || typeof msg !== "object") return;
    if (msg.version !== 1) {
      warnOnce("version:" + msg.version, `ignored messages with version ${msg.version} ` +
               "(this adapter reads version 1).");
      return;
    }
    if (msg.type === "frame") {
      if (Array.isArray(msg.hands)) latestFrame = { hands: msg.hands, receivedAt: lastMessageAt };
    } else if (msg.type === "event") {
      if (!KNOWN_EVENTS.includes(msg.name)) {
        warnOnce("event:" + msg.name, `ignored unknown event name ${JSON.stringify(msg.name)}.`);
        return;
      }
      handleEvent(msg);
    } else {
      warnOnce("type:" + msg.type, `ignored unknown message type ${JSON.stringify(msg.type)}.`);
    }
  }

  const validPoint = (m) => Number.isInteger(m.hand_id) &&
    typeof m.x === "number" && Number.isFinite(m.x) &&
    typeof m.y === "number" && Number.isFinite(m.y);

  /** Events are processed at once, in order, at the event's own position. */
  function handleEvent(msg) {
    if (!validPoint(msg)) return;
    const now = performance.now();
    const hand = getHand(msg.hand_id);
    placeHand(hand, msg.x, msg.y, now);
    emit("event", Object.freeze({ name: msg.name, handId: msg.hand_id, x: hand.x, y: hand.y,
                                  timestampMs: msg.timestamp_ms }));
    if (calib || !started() || !controls(hand)) return;
    const pointer = pointerOf(hand);
    const blocked = inBlockedZone(hand.x, hand.y);

    switch (msg.name) {
      case "select":
        pointer.holdStart = null;
        if (config.tap === "select" && !blocked) {
          const hit = hitTest(hand.px, hand.py);
          if (hit && !hit.el.closest("[data-hand-ignore]")) tap(pointer, hand.px, hand.py);
        }
        break;
      case "hold_start":
        pointer.holdStart = now;
        break;
      case "hold_cancel":
        pointer.holdStart = null;
        break;
      case "grab":
        if (!pointer.pressed && !blocked) {
          pointer.dwell.root = null;
          pressDown(pointer, hand.px, hand.py);
        }
        break;
      case "release":
        if (pointer.pressed && !pointer.tapping) pressUp(pointer, hand.px, hand.py);
        break;
    }
  }

  /** Once per animation frame: apply the newest frame, dwell, losses, the overlay. */
  function tick() {
    rafId = requestAnimationFrame(tick);
    const now = performance.now();

    if (status === "connected" && now - lastMessageAt > config.staleMs) {
      setStatus("silent");
    }
    if (status !== "connected") {
      for (const hand of Array.from(hands.values())) dropHand(hand);
      latestFrame = null;
    }

    if (latestFrame) {
      for (const h of latestFrame.hands) {
        if (!h || !Number.isInteger(h.id) || typeof h.x !== "number" || typeof h.y !== "number" ||
            !Number.isFinite(h.x) || !Number.isFinite(h.y)) continue;
        placeHand(getHand(h.id), h.x, h.y, latestFrame.receivedAt, true);
      }
      latestFrame = null;
    }

    for (const hand of Array.from(hands.values())) {
      if (now - hand.lastSeen > config.lostGraceMs) dropHand(hand);
    }

    if (calib) {                          // calibrating: nothing goes to the page
      for (const hand of hands.values()) {
        if (hand.pointer && hand.pointer.pressed) cancelPress(hand.pointer);
      }
      if (calib.mode === "corners") updateCalibration(now);
      overlay.draw(new Map());
      overlay.drawCalibration(now);
      if (listeners.hands.size) emit("hands", api.hands);
      return;
    }

    const rings = new Map();
    for (const hand of hands.values()) {
      if (!started() || !controls(hand)) {
        if (hand.pointer && hand.pointer.pressed) cancelPress(hand.pointer);  // lost control
        continue;
      }
      const pointer = pointerOf(hand);
      if (pointer.pressed && !pointer.tapping) {
        if (inBlockedZone(hand.x, hand.y)) cancelPress(pointer);
        else pressMove(pointer, hand.px, hand.py);
      }
      if (config.tap === "dwell") {
        const progress = updateDwell(pointer, now);
        if (progress !== null) rings.set(hand.id, progress);
      } else if (pointer.holdStart !== null) {
        rings.set(hand.id, Math.min(1, (now - pointer.holdStart) / config.selectHoldMs));
      }
    }
    overlay.draw(rings);
    if (listeners.hands.size) emit("hands", api.hands);
  }

  // --- connection ------------------------------------------------------------

  function connect() {
    if (!running) return;
    let ws;
    try {
      ws = new WebSocket(config.url);
    } catch (e) {
      warnOnce("url:" + config.url, `cannot connect to ${config.url}: ${e.message}`);
      scheduleReconnect();
      return;
    }
    socket = ws;
    ws.onopen = () => {
      if (socket !== ws) return;
      backoffMs = BACKOFF_START_MS;
      lastMessageAt = performance.now();
      setStatus("connected");
    };
    ws.onmessage = (e) => { if (socket === ws) onMessage(e.data); };
    ws.onclose = () => {
      if (socket !== ws) return;
      socket = null;
      scheduleReconnect();
    };
    ws.onerror = () => { /* onclose follows and reconnects */ };
  }

  function scheduleReconnect() {
    if (!running) return;
    setStatus("reconnecting");
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, backoffMs);
    backoffMs = Math.min(backoffMs * 2, BACKOFF_MAX_MS);
  }

  function closeSocket() {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    if (socket) {
      const ws = socket;
      socket = null;
      ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null;
      try { ws.close(1000); } catch (e) { /* already closed */ }
    }
  }

  // --- calibration: storage ---------------------------------------------------------

  const STORAGE_KEY = "handAdapter.calibration.v1";
  const isPoint = (p) => p && typeof p.x === "number" && typeof p.y === "number" &&
    Number.isFinite(p.x) && Number.isFinite(p.y);

  /** Check a calibration object and compute its mapping. Throws Error with the reason. */
  function makeCalibration(obj) {
    if (!obj || typeof obj !== "object") throw new Error("calibration must be an object");
    const { camera, screen } = obj;
    if (!Array.isArray(camera) || camera.length !== 4 || !camera.every(isPoint) ||
        !Array.isArray(screen) || screen.length !== 4 || !screen.every(isPoint)) {
      throw new Error("calibration needs 'camera' and 'screen': 4 points {x, y} each");
    }
    const problem = quadProblem(camera);
    if (problem) throw new Error("calibration rejected: " + problem);
    const matrix = homography(camera, screen);
    if (!matrix) throw new Error("calibration rejected: the points give no mapping");
    const w = camera.map((p) => matrix[6] * p.x + matrix[7] * p.y + matrix[8]);
    if (!(w.every((v) => v > 0) || w.every((v) => v < 0))) {
      throw new Error("calibration rejected: the points are crossed");
    }
    return {
      version: 1,
      camera: camera.map((p) => ({ x: p.x, y: p.y })),
      screen: screen.map((p) => ({ x: p.x, y: p.y })),
      screenWidth: Number.isFinite(obj.screenWidth) ? obj.screenWidth : window.innerWidth,
      screenHeight: Number.isFinite(obj.screenHeight) ? obj.screenHeight : window.innerHeight,
      createdAt: typeof obj.createdAt === "string" ? obj.createdAt : new Date().toISOString(),
      matrix,
    };
  }

  function publicCalibration() {
    return calibration ? JSON.parse(JSON.stringify(calibration)) : null;
  }

  function storeCalibration() {
    try {
      if (calibration) localStorage.setItem(STORAGE_KEY, JSON.stringify(calibration));
      else localStorage.removeItem(STORAGE_KEY);
    } catch (e) {
      warnOnce("storage-write", `cannot store the calibration (${e.name}); it lasts until ` +
               "the page is closed. Use exportCalibration() to keep it.");
    }
  }

  function loadStoredCalibration() {
    let text = null;
    try {
      text = localStorage.getItem(STORAGE_KEY);
    } catch (e) {
      warnOnce("storage-read", `cannot read a stored calibration (${e.name}).`);
      return;
    }
    if (!text) return;
    try {
      calibration = makeCalibration(JSON.parse(text));
    } catch (e) {
      warnOnce("storage-bad", `ignored the stored calibration: ${e.message}.`);
    }
  }

  function setCalibration(obj) {
    calibration = makeCalibration(obj);
    storeCalibration();
    return publicCalibration();
  }

  function markerPoints() {
    const m = config.calibInsetPct / 100;
    return [{ x: m, y: m }, { x: 1 - m, y: m }, { x: 1 - m, y: 1 - m }, { x: m, y: 1 - m }];
  }

  // --- calibration: the procedure ------------------------------------------------------

  const CORNER_NAMES = ["top-left", "top-right", "bottom-right", "bottom-left"];

  function calibrate(mode) {
    if (!running) start();
    for (const hand of hands.values()) {
      if (hand.pointer && hand.pointer.pressed) cancelPress(hand.pointer);
    }
    calib = mode === "test" ? { mode: "test" }
      : { mode: "corners", step: 0, points: [], samples: [], sampleStart: 0,
          markers: markerPoints() };
    overlay.showCalibration();
    return api;
  }

  function endCalibration(message) {
    calib = null;
    overlay.hideCalibration();
    if (message) overlay.toast(message);
  }

  function median(values) {
    const v = values.slice().sort((a, b) => a - b);
    const mid = v.length >> 1;
    return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
  }

  /** Record one corner; after the 4th, compute and store the calibration. */
  function takeCorner(point) {
    calib.points.push(point);
    calib.samples = [];
    calib.step += 1;
    if (calib.step < 4) return;
    try {
      setCalibration({ camera: calib.points, screen: calib.markers,
                       screenWidth: window.innerWidth, screenHeight: window.innerHeight });
      endCalibration("Calibration saved");
    } catch (e) {
      calib.step = 0;
      calib.points = [];
      calib.lastError = e.message;
      overlay.toast(`${e.message.replace("calibration rejected: ", "Calibration failed: ")}. ` +
                    "Start again at the top-left corner.", 4000);
    }
  }

  /** One animation frame of sampling: the earliest hand must rest calibHoldMs. */
  function updateCalibration(now) {
    const hand = firstHand();
    if (!hand) {
      calib.samples = [];
      return;
    }
    const s = { x: hand.cx, y: hand.cy };
    if (calib.samples.length &&
        Math.hypot(s.x - calib.samples[0].x, s.y - calib.samples[0].y) > config.calibMaxSpread) {
      calib.samples = [];                 // the finger moved: start this corner again
      calib.restarts = (calib.restarts || 0) + 1;
    }
    if (!calib.samples.length) calib.sampleStart = now;
    calib.samples.push(s);
    if (now - calib.sampleStart >= config.calibHoldMs) {
      takeCorner({ x: median(calib.samples.map((p) => p.x)),
                   y: median(calib.samples.map((p) => p.y)) });
    }
  }

  function calibrationProgress(now) {
    if (!calib || calib.mode !== "corners" || !calib.samples.length) return 0;
    return Math.min(1, (now - calib.sampleStart) / config.calibHoldMs);
  }

  /** Real keys only: Ctrl+Alt+C starts; while calibrating Esc, Space and Backspace. */
  function onCalibrationKey(e) {
    if (!e.isTrusted) return;
    const swallow = () => { e.preventDefault(); e.stopImmediatePropagation(); };
    if (e.ctrlKey && e.altKey && e.code === "KeyC") {
      swallow();
      calibrate();
      return;
    }
    if (!calib) return;
    if (e.key === "Escape") {
      swallow();
      endCalibration(calib.mode === "test" ? null : "Calibration cancelled");
    } else if (calib.mode === "corners" && e.code === "Space") {
      swallow();
      const hand = firstHand();
      if (hand) takeCorner({ x: hand.cx, y: hand.cy });
      else overlay.toast("No hand seen");
    } else if (calib.mode === "corners" && e.key === "Backspace") {
      swallow();
      if (calib.step > 0) {
        calib.step -= 1;
        calib.points.pop();
      }
      calib.samples = [];
    }
  }

  // --- start overlay ("Click or press a key to start") -----------------------

  function onTrustedInput(e) {
    if (!e.isTrusted || userStarted) return;
    userStarted = true;
    if (e.type === "keydown") overlay.hideVeil();
    // pointerdown: keep the veil until its click is over, so the page never gets it
  }

  function stopAtVeil(e) {
    e.stopPropagation();
    if (e.type === "click") {
      e.preventDefault();
      overlay.hideVeil();
    } else if (e.type === "pointerup") {
      later(() => overlay.hideVeil(), 400);    // no click came (e.g. the press moved)
    }
  }

  // --- overlay (shadow DOM, never a target) ------------------------------------

  const overlay = {
    host: null, root: null, dots: new Map(), badge: null, veil: null,

    create() {
      const host = document.createElement("div");
      host.setAttribute("data-hand-adapter", "");
      host.style.cssText = "position:fixed;inset:0;pointer-events:none;" +
        "z-index:2147483647;margin:0;padding:0;border:0;background:none;";
      const root = host.attachShadow({ mode: "open" });
      root.innerHTML = `<style>
        :host { all: initial; }
        .dot { position: fixed; left: 0; top: 0; width: 22px; height: 22px; margin: -11px 0 0 -11px;
               border-radius: 50%; border: 3px solid var(--c); box-sizing: border-box;
               background: transparent; pointer-events: none; }
        .dot.pressed { background: var(--c); }
        .dot.ignored { opacity: .55; border-style: dashed; }   /* not controlling the page */
        .ring { position: absolute; left: -17px; top: -17px; width: 50px; height: 50px; }
        .ring circle { fill: none; stroke: var(--c); stroke-width: 4; stroke-linecap: round;
                       transform: rotate(-90deg); transform-origin: 50% 50%; }
        .badge { position: fixed; right: 10px; top: 10px; padding: 4px 10px; border-radius: 12px;
                 font: 13px/1.4 system-ui, sans-serif; color: #fff; background: #b45309; }
        .badge.connected { background: #15803d; }
        .veil { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center;
                background: rgba(0,0,0,.72); color: #fff; font: 32px/1.3 system-ui, sans-serif;
                pointer-events: auto; cursor: pointer; text-align: center; }
        .veil { z-index: 1; }
        .calib { position: fixed; inset: 0; z-index: 2; background: rgba(15,23,42,.55);
                 font: 20px/1.4 system-ui, sans-serif; color: #fff; }
        .calib.test { background-color: rgba(15,23,42,.35);
          background-image: linear-gradient(rgba(255,255,255,.35) 1px, transparent 1px),
                            linear-gradient(90deg, rgba(255,255,255,.35) 1px, transparent 1px);
          background-size: 10% 10%; }
        .calib .help { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
                       max-width: 70%; padding: 16px 22px; border-radius: 12px; text-align: center;
                       background: rgba(0,0,0,.6); }
        .calib .help small { display: block; margin-top: 6px; font-size: 15px; opacity: .8; }
        .marker { position: absolute; width: 0; height: 0; }
        .marker::before, .marker::after { content: ""; position: absolute; background: #facc15; }
        .marker::before { left: -22px; top: -2px; width: 44px; height: 4px; }
        .marker::after { left: -2px; top: -22px; width: 4px; height: 44px; }
        .marker svg { position: absolute; left: -30px; top: -30px; width: 60px; height: 60px; }
        .marker circle { fill: none; stroke: #facc15; stroke-width: 5;
                         transform: rotate(-90deg); transform-origin: 50% 50%; }
        .marker.small::before { left: -10px; width: 20px; }
        .marker.small::after { top: -10px; height: 20px; }
        .dot { z-index: 3; }
        .badge { z-index: 4; }
        .toast { position: fixed; left: 50%; bottom: 8%; transform: translateX(-50%); z-index: 5;
                 padding: 10px 18px; border-radius: 10px; background: rgba(0,0,0,.8); color: #fff;
                 font: 18px/1.4 system-ui, sans-serif; }
        [hidden] { display: none !important; }
      </style><div class="badge" hidden></div><div class="toast" hidden></div>`;
      this.host = host;
      this.root = root;
      this.badge = root.querySelector(".badge");
      this.toastEl = root.querySelector(".toast");
      document.documentElement.appendChild(host);
      if (!started()) {
        const veil = document.createElement("div");
        veil.className = "veil";
        veil.textContent = "Click or press a key to start";
        for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "click",
                            "touchstart", "touchend", "dblclick", "contextmenu"]) {
          veil.addEventListener(type, stopAtVeil);
        }
        root.appendChild(veil);
        this.veil = veil;
      }
      updateBadge();
    },

    showCalibration() {
      if (!this.root) return;
      this.hideCalibration();
      const layer = document.createElement("div");
      layer.className = "calib" + (calib.mode === "test" ? " test" : "");
      if (calib.mode === "test") {
        layer.innerHTML = '<div class="help">Calibration test: each dot should be under ' +
          "its finger. Touch the crosses to check the corners.<small>Esc: close</small></div>";
        for (const p of markerPoints()) {
          const m = document.createElement("div");
          m.className = "marker small";
          m.style.left = p.x * 100 + "%";
          m.style.top = p.y * 100 + "%";
          layer.appendChild(m);
        }
      } else {
        layer.innerHTML = '<div class="marker"><svg viewBox="0 0 60 60">' +
          '<circle cx="30" cy="30" r="26" pathLength="100"></circle></svg></div>' +
          '<div class="help"></div>';
      }
      this.root.appendChild(layer);
      this.calibLayer = layer;
    },

    hideCalibration() {
      if (this.calibLayer) this.calibLayer.remove();
      this.calibLayer = null;
    },

    drawCalibration(now) {
      const layer = this.calibLayer;
      if (!layer || !calib || calib.mode !== "corners") return;
      const p = calib.markers[Math.min(calib.step, 3)];
      const marker = layer.querySelector(".marker");
      marker.style.left = p.x * 100 + "%";
      marker.style.top = p.y * 100 + "%";
      marker.dataset.corner = String(calib.step);
      const progress = calibrationProgress(now);
      marker.firstChild.firstChild.style.strokeDasharray = `${Math.round(progress * 100)} 100`;
      marker.dataset.progress = progress.toFixed(2);
      const help = layer.querySelector(".help");
      const text = "Calibration: hold a finger on the yellow cross " +
        `(${CORNER_NAMES[Math.min(calib.step, 3)]}, ${Math.min(calib.step + 1, 4)} of 4)`;
      if (help.dataset.text !== text) {
        help.dataset.text = text;
        help.textContent = text;
        const small = document.createElement("small");
        small.textContent = "Space: take it now · Backspace: back one corner · Esc: cancel";
        help.appendChild(small);
      }
    },

    toast(text, ms) {
      const el = this.toastEl;
      if (!el) return;
      el.textContent = text;
      el.hidden = false;
      clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => { el.hidden = true; }, ms || 2000);
    },

    hideVeil() {
      if (this.veil) this.veil.remove();
      this.veil = null;
    },

    destroy() {
      clearTimeout(this.toastTimer);
      if (this.host) this.host.remove();
      this.host = this.root = this.badge = this.veil = this.calibLayer = this.toastEl = null;
      this.dots.clear();
    },

    draw(rings) {
      if (!this.root) return;
      for (const [id, dot] of this.dots) {
        if (!hands.has(id) || !config.showDots) {
          dot.remove();
          this.dots.delete(id);
        }
      }
      if (!config.showDots) return;
      for (const hand of hands.values()) {
        let dot = this.dots.get(hand.id);
        if (!dot) {
          dot = document.createElement("div");
          dot.className = "dot";
          dot.dataset.hand = String(hand.id);
          dot.style.setProperty("--c", DOT_COLORS[(hand.id - 1 + DOT_COLORS.length * 1000)
                                                  % DOT_COLORS.length]);
          dot.innerHTML = '<svg class="ring" viewBox="0 0 50 50" hidden>' +
                          '<circle cx="25" cy="25" r="21" pathLength="100"></circle></svg>';
          this.root.appendChild(dot);
          this.dots.set(hand.id, dot);
        }
        dot.style.transform = `translate(${hand.px}px, ${hand.py}px)`;
        dot.classList.toggle("pressed", !!(hand.pointer && hand.pointer.pressed));
        dot.classList.toggle("ignored", !controls(hand));
        const ring = dot.firstChild;
        const progress = rings.get(hand.id);
        if (progress === undefined) {
          ring.setAttribute("hidden", "");
          dot.removeAttribute("data-progress");
        } else {
          ring.removeAttribute("hidden");
          ring.firstChild.style.strokeDasharray = `${Math.round(progress * 100)} 100`;
          dot.dataset.progress = progress.toFixed(2);
        }
      }
    },
  };

  function updateBadge() {
    const badge = overlay.badge;
    if (!badge) return;
    const debug = /[?&]debug\b/.test(location.search);
    const text = { connecting: "connecting", connected: "connected",
                   reconnecting: "reconnecting", silent: "tracker silent" }[status] || status;
    badge.textContent = `hands: ${text}`;
    badge.className = "badge " + status;
    badge.hidden = !config.showBadge || (status === "connected" && !debug) || status === "stopped";
  }

  // --- start / stop and the API ------------------------------------------------

  function start() {
    if (running) return api;
    if (!document.body) {                  // script in <head>: wait for the page
      document.addEventListener("DOMContentLoaded", start, { once: true });
      return api;
    }
    running = true;
    if (config.detectListeners) trackListeners(true);
    patchCapture(window);
    overlay.create();
    for (const type of ["pointerdown", "click", "keydown"]) {
      window.addEventListener(type, onTrustedInput, true);
    }
    window.addEventListener("keydown", onCalibrationKey, true);
    window.addEventListener("pagehide", stop);
    setStatus("connecting");
    connect();
    rafId = requestAnimationFrame(tick);
    if (!urlCalibrationDone) {             // ?calibrate or ?calibrate=test
      urlCalibrationDone = true;
      const value = new URLSearchParams(location.search).get("calibrate");
      if (value !== null) calibrate(value === "test" ? "test" : undefined);
    }
    return api;
  }

  /** Remove everything: socket, timers, listeners, patches, overlay. Safe to call twice. */
  function stop() {
    document.removeEventListener("DOMContentLoaded", start);
    if (!running) return api;
    for (const hand of Array.from(hands.values())) dropHand(hand);
    running = false;
    closeSocket();
    cancelAnimationFrame(rafId);
    rafId = null;
    for (const id of timers) clearTimeout(id);
    timers.clear();
    for (const type of ["pointerdown", "click", "keydown"]) {
      window.removeEventListener(type, onTrustedInput, true);
    }
    window.removeEventListener("keydown", onCalibrationKey, true);
    window.removeEventListener("pagehide", stop);
    calib = null;
    trackListeners(false);
    unpatchAll();
    overlay.destroy();
    owner = null;
    hands.clear();
    pointersById.clear();
    latestFrame = null;
    setStatus("stopped");
    return api;
  }

  const api = {
    /** Change options at any time, e.g. configure({mode: "all"}). */
    configure(options) {
      const oldUrl = config.url;
      applyOptions(options, "configure()");
      if (running && config.url !== oldUrl) {
        closeSocket();
        backoffMs = BACKOFF_START_MS;
        setStatus("connecting");
        connect();
      }
      if (started()) overlay.hideVeil();
      updateBadge();
      return api;
    },
    /** Calibration hook: fn({x, y}) -> {x, y}, both 0-1 screen coordinates. null removes it. */
    setTransform(fn) {
      if (fn !== null && typeof fn !== "function") {
        console.warn(`${TAG} setTransform needs a function or null.`);
        return api;
      }
      transform = fn;
      return api;
    },
    start,
    stop,
    /** Start the 4-corner calibration, or calibrate("test") for the check grid. */
    calibrate(mode) { return calibrate(mode); },
    /** The current calibration (a copy) or null. */
    getCalibration() { return publicCalibration(); },
    /** Use and store a calibration {camera: [4 points], screen: [4 points], ...}.
     *  Throws an Error saying why when it is not usable. */
    setCalibration(obj) { return setCalibration(obj); },
    clearCalibration() {
      calibration = null;
      storeCalibration();
      return api;
    },
    exportCalibration() { return JSON.stringify(publicCalibration()); },
    importCalibration(json) {
      const obj = typeof json === "string" ? JSON.parse(json) : json;
      return setCalibration(obj);
    },
    /** Why a dwell would or would not click element el: {clickable, root, reason}. */
    inspect(el) {
      const { root, reason } = classify(el);
      return { clickable: !!root, root, reason };
    },
    /** Current hands: [{id, x, y, screenX, screenY, active, pressed}] (a copy). */
    get hands() {
      return Array.from(hands.values()).sort((a, b) => a.order - b.order).map((h) =>
        Object.freeze({ id: h.id, x: h.x, y: h.y, screenX: h.px, screenY: h.py,
                        active: started() && controls(h), offTable: !!h.off,
                        pressed: !!(h.pointer && h.pointer.pressed) }));
    },
    get status() { return status; },
    /** "corners" or "test" while calibrating, else null. */
    get calibrating() { return calib ? calib.mode : null; },
    /** Calibration progress for tests and tools: {step, restarts, lastError} or null. */
    get calibrationState() {
      return calib && calib.mode === "corners"
        ? { step: calib.step, restarts: calib.restarts || 0, lastError: calib.lastError || null }
        : null;
    },
    get config() { return Object.freeze(Object.assign({}, config)); },
    /** on("hands" | "event" | "status", fn). Returns a function that removes fn. */
    on(name, fn) {
      if (!listeners[name] || typeof fn !== "function") {
        console.warn(`${TAG} on() needs "hands", "event" or "status" and a function.`);
        return () => {};
      }
      listeners[name].add(fn);
      return () => listeners[name].delete(fn);
    },
  };

  loadStoredCalibration();
  Object.defineProperty(window, "HandAdapter", { value: Object.freeze(api), configurable: true });
  start();
})();
