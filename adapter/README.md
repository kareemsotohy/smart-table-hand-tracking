# Browser adapter: play touch games with tracked hands

`hand-adapter.js` lets an existing browser game that works with touch run on
the smart table without changing the game. It connects to the hand tracker
(`python main.py`), shows a dot for every hand, and turns hands into the same
pointer events a finger on a tablet produces.

## Add it to a game

On the table, don't change the game files: serve them with
`dev_server.py --games` (see [Serving the games](#serving-the-games)), which
adds the script for you. To add it by hand, copy `hand-adapter.js` next to
the game's HTML file and put this line **first in `<head>`**, before the
game's own scripts:

```html
<script src="hand-adapter.js"></script>
```

It has to come first so it can see which elements get `click`,
`pointerdown` or `pointerup` listeners (see *Clickable* below).

That's all. The script has no dependencies, needs no build step and makes no
network connection except the WebSocket to the tracker. It also works when
the game is opened as a file (`file:///...`). Supported browsers: current
Chrome and Edge.

When the page opens, a dark screen says **"Click or press a key to start"**.
Click once with a real mouse (or press a key, or touch the screen). Before
that, the adapter sends nothing. See [The start screen](#the-start-screen).

## What a hand does

| The player... | The game receives |
|---|---|
| rests the finger on something clickable for `dwellMs` (0.7 s) | a tap: `pointerdown`, `pointerup`, `click` |
| grabs (tracker event `grab`), moves, lets go (`release`) | `pointerdown`, `pointermove`s, `pointerup` (a drag) |
| moves the hand without grabbing | nothing (a finger above a tablet sends nothing either) |

A ring around the hand's dot fills while a dwell click is coming. The dot is
filled while the hand is pressing.

**Clickable** means: the element (or its outermost parent with the same
cursor) has CSS `cursor: pointer`, or it is a `button`, `a[href]`,
`[role=button]`, `input[type=button|submit]`, `summary` or `label`, or
(`detectListeners`, on by default) it or a parent below `<body>` has a
`click`, `pointerdown` or `pointerup` listener (also inline `onclick=...` or
`el.onpointerdown = ...`). Listeners on `window`, `document`, `<html>` and
`<body>` don't count. Elements with `cursor: grab` or `cursor: grabbing`, and
elements with a `pointerdown` listener but no `click` listener and
`touch-action: none`, look like things to drag: they are never
dwell-clicked. After a dwell click the hand must leave the element (for
250 ms) before it can click it again. `HandAdapter.inspect(element)` says
what a dwell would do there and why.

**Events as a real touch:** `pointerType` is `"touch"`, `pointerId` is
`100 + hand id`, `isPrimary` is true only for the oldest pressing pointer.
Order: `pointerover`, `pointerenter`, `pointerdown`, `pointermove` (only while
pressed), `pointerup`, `pointerout`, `pointerleave`, then `click` if the
pointer moved no more than `clickSlopPx` between down and up. `pointerenter`
and `pointerleave` go to each element in the chain without bubbling, as in
browsers. No mouse events (`mousedown`, ...) are sent. If a pressing hand is
lost for `lostGraceMs`, the game gets `pointercancel`.

`setPointerCapture`, `releasePointerCapture` and `hasPointerCapture` work for
the adapter's pointers (the browser would refuse them), including
`gotpointercapture` and `lostpointercapture`, so usual drag code works.
Same-origin iframes (also `srcdoc`) get events too.

## Single-child desk check

See the [macOS setup](../README.md#single-child-desk-prototype-on-macos).
Use `--desk` with the real tracker. It disables the scripted scene and applies
`desk.json` when serving games. For custom options use `--games PATH --config FILE`
instead. Settings merge in order from `*`, the filename and the relative path
(e.g. `shapes/index.html`). The diagnostic page has its own desk settings.

## Modes

| `mode` | Who controls the page |
|---|---|
| `"first"` (default) | Only the hand that appeared first. Other hands get a dimmed dot and do nothing. When the controlling hand is lost for `lostGraceMs`, the earliest of the remaining hands takes over |
| `"movement"` | The first hand to move 5% in normalized screen coordinates gets control until it leaves the calibrated area or expires. No outside margin. A new hand must move to take over. |
| `"all"` | Every hand is its own pointer (multi-touch) |

| `tap` | How a tap happens |
|---|---|
| `"dwell"` (default) | The adapter clicks when the hand rests on a clickable element for `dwellMs` |
| `"select"` | The tracker's `select` event (finger held still, see `docs/message-format.md`) taps at its position; the ring fills from `hold_start` over `selectHoldMs` |

## Options

Set them in any of these ways (later ones win):

```html
<script>window.HandAdapterConfig = { mode: "all", dwellMs: 900 };</script>
<script src="hand-adapter.js" data-mode="all" data-dwell-ms="900"></script>
<script>HandAdapter.configure({ dwellMs: 900 });</script>
```

`data-*` names are the option names in kebab case (`dwellMs` -> `data-dwell-ms`;
`blockedZones` takes JSON). A bad value is ignored with a console warning.

| Option | Default | Meaning |
|---|---|---|
| `url` | `"ws://localhost:8765"` | The tracker's WebSocket address |
| `mode` | `"first"` | `"first"`, `"movement"` or `"all"`, see above |
| `tap` | `"dwell"` | `"dwell"` or `"select"`, see above |
| `dwellMs` | 700 | Resting time for a dwell click, ms. A starting value, to be tuned with children |
| `dwellLeaveGraceMs` | 150 | The hand may leave the element this long without restarting the dwell |
| `selectHoldMs` | 1000 | Select mode: how long the ring takes to fill after `hold_start` |
| `tapPressMs` | 50 | Time between `pointerdown` and `pointerup` of a tap |
| `clickSlopPx` | 24 | A press that moved further than this gives no `click` |
| `lostGraceMs` | 500 | A hand missing this long is gone (a pressing hand is cancelled) |
| `staleMs` | 1000 | No message from the tracker this long: all hands are gone, badge "tracker silent" |
| `requireStart` | `true` | Show the start screen |
| `showDots` | `true` | Show a dot per hand |
| `showBadge` | `true` | Show the connection badge when not connected |
| `blockedZones` | `[]` | Rectangles `{x, y, w, h}` in 0-1 screen coordinates where no events are sent; a press moving into one is cancelled |
| `mirrorX` | `false` | Mirror left and right. A development aid for a laptop webcam facing you; ignored once calibrated |
| `detectListeners` | `true` | Elements with `click`/`pointerdown`/`pointerup` listeners count as clickable |
| `calibInsetPct` | 5 | Calibration markers: distance from the screen edges, % (0-45) |
| `calibHoldMs` | 1500 | Calibration: how long the finger must rest on a marker |
| `calibMaxSpread` | 0.02 | Calibration: moving more than this (camera units) restarts the corner |

**Blocked zones:** the games open a hidden researcher panel after a long
press in a screen corner. To keep hands from opening it, block that corner.
Known so far:

| Game | Researcher corner (1.4 s press) | `blockedZones` |
|---|---|---|
| Animals (`zoo-story2-...html`) | meant as top-right, about 12 % x 12 %; **but the code reacts at the top-left** (`clientX < 12 %`, `clientY < 12 %`): block the top-left until the game team confirms | `[{"x": 0, "y": 0, "w": 0.12, "h": 0.12}]` (top-right would be `{"x": 0.88, "y": 0, "w": 0.12, "h": 0.12}`) |
| Toy shop (`toyshop...html`) | bottom-left, about 9 % x 12 % | `[{"x": 0, "y": 0.88, "w": 0.09, "h": 0.12}]` |

Other games may have similar corners: check the report of
`check_games.py` ("Page-level click/pointer listeners" and the corner
suggestions) and the game code.

### Per element

| Attribute | Effect |
|---|---|
| `data-hand-ignore` | Never dwell-clicked (also its children) |
| `data-hand-dwell="300"` | This element's dwell time in ms |

## Messages it reads

The tracker's messages (`docs/message-format.md`, version 1): `frame` (hand
positions, applied once per animation frame) and the events `select`,
`hold_start`, `hold_cancel`, `grab`, `release` (processed at once, at the
event's own position). `grab` and `release` are reserved: the tracker
does not send them in v1.0.0 (no pinch detection), so with the real tracker
drags only happen if a game or tool sends them; `dev_server.py`'s demo scene
does. Messages that are not valid JSON, have another `version`,
or an unknown `type` or event name are ignored (each kind logged once in the
console). Positions outside 0-1 are clamped. The adapter reconnects on its
own (every 0.5 s, slowing to every 5 s).

Positions: camera `x`, `y` (0-1, not mirrored) go through the calibration
(below) to the screen. Without a calibration they go straight to
`x * innerWidth`, `y * innerHeight` (with `mirrorX`, `1 - x`).
`HandAdapter.setTransform(fn)` overrides both.

## Calibration

The camera sees the table at an angle, maybe rotated or mirrored. The
calibration finds out where the screen is in the camera picture, from four
points, so the dot is right under the finger everywhere, also beyond the
markers. Rotation and mirroring are part of it: leave `mirrorX` off.

1. Start the tracker and open a game (or `demo.html`).
2. Press **Ctrl+Alt+C** (or add `?calibrate` to the URL, or call
   `HandAdapter.calibrate()`).
3. A yellow cross appears in the **top-left** corner. Put one finger on it
   and hold still. The ring fills in 1.5 s (`calibHoldMs`); moving more than
   `calibMaxSpread` starts the ring again. The middle (median) of the samples
   is taken.
4. Do the same at **top-right**, **bottom-right** and **bottom-left**.
5. "Calibration saved" appears. It is stored in the browser
   (`localStorage`, key `handAdapter.calibration.v1`, with the points, the
   screen size and the time) and loaded again on every page of the same origin.

Keys while calibrating: **Space** takes the current fingertip at once,
**Backspace** goes back one corner, **Esc** cancels (the old calibration
stays). Only one hand should be on the table: the first one seen is used.

If three points lie (almost) in one line, or the order is crossed (e.g.
bottom-left before bottom-right), the calibration is refused with a message
and starts again at top-left.

**Check it:** `?calibrate=test` (or `HandAdapter.calibrate("test")`) shows a
grid, crosses at the marker positions and a dot for every hand, and sends
nothing to the game. Esc closes it.

**Off the table:** a hand that maps further than 2 % outside the screen (an
arm reaching in from the side, a hand on the frame) gets a dimmed dot and
sends no events; in mode `"first"` the next hand on the table controls the
page.

Keep a copy, or move it to another browser or computer:

```js
const json = HandAdapter.exportCalibration();   // a JSON string
HandAdapter.importCalibration(json);            // checks it, uses it, stores it
HandAdapter.getCalibration();                   // the current one, or null
HandAdapter.setCalibration({camera: [4 points], screen: [4 points]});
HandAdapter.clearCalibration();
```

Points are `{x, y}` in 0-1, in the order top-left, top-right, bottom-right,
bottom-left. Recalibrate when the camera or the screen moved, or the screen
resolution changed.

## The start screen

Games start their narration sound on the first real touch or key press, and
browsers do not count synthetic events as one. So the adapter first shows
"Click or press a key to start" and sends no events until a real
`pointerdown`, `click` or `keydown`. That first click is stopped at the start
screen, so the game does not receive it. Turn it off with
`requireStart: false` only if the game needs no sound.

## Serving the games

    python adapter\dev_server.py --games "C:\path\to\games"

serves the folder at http://localhost:8000/games/ (a list of the games) and
puts `<script src="/hand-adapter.js"></script>` right after `<head>` in every
HTML page it sends. The files on disk are not changed; the script comes from
this `adapter/` folder, so an update of the adapter reaches every game at once.

Why one server for all games: the calibration is stored per origin. All games
on `http://localhost:8000` share one calibration. Opened as files
(`file:///...`), whether pages share `localStorage` depends on the browser and
its settings, so the calibration may be lost or kept per game.

Options: `--port` (HTTP, default 8000), `--no-inject` (serve the games
unchanged), `--config FILE` (adapter options per game, below), `--scene`
(also play the scripted demo hands; off with `--games`, because the real
tracker uses the WebSocket port).

Per-game options, e.g. the researcher corners, without touching the games:

```json
{
  "*": {"dwellMs": 800},
  "zoo-story2-trough-5cfd9642 (1).html": {"blockedZones": [{"x": 0, "y": 0, "w": 0.12, "h": 0.12}]},
  "toyshop (1).html": {"blockedZones": [{"x": 0, "y": 0.88, "w": 0.09, "h": 0.12}]}
}
```

`"*"` applies to every game; a file's own entry is added on top. They are set
as `window.HandAdapterConfig` before the adapter loads.

## Running a game on the table

Start the tracker (`python main.py`) and the game server
(`python adapter\dev_server.py --games ...`), then open the game in Chrome
in kiosk mode (full screen, no browser bars):

    chrome.exe --kiosk --autoplay-policy=no-user-gesture-required "http://localhost:8000/games/toyshop (1).html"

`--autoplay-policy=no-user-gesture-required` lets the game play sound without
a real click; one click on the start screen is still needed while
`requireStart` is on. Calibrate once (Ctrl+Alt+C) after setting up the
table; every game on the server uses it. Close kiosk mode with Alt+F4.

## JavaScript API

```js
HandAdapter.configure({ mode: "all" });      // change options
HandAdapter.setTransform(({x, y}) => ({x, y}));   // 0-1 -> 0-1, overrides the calibration
HandAdapter.calibrate();          // calibrate("test") for the check grid
HandAdapter.calibrating;          // "corners", "test" or null
HandAdapter.getCalibration(), setCalibration(obj), clearCalibration(),
  exportCalibration(), importCalibration(json)    // see Calibration
HandAdapter.inspect(element);     // {clickable, root, reason}: what a dwell would do
HandAdapter.hands;   // [{id, x, y, screenX, screenY, active, offTable, pressed}]
HandAdapter.status;  // "connecting", "connected", "reconnecting", "silent", "stopped"
const off = HandAdapter.on("hands" | "event" | "status", fn);   // off() removes it
HandAdapter.stop();  // removes everything (socket, listeners, patches, overlay)
HandAdapter.start(); // starts again
```

Loading the script twice does nothing the second time (a console warning).
Inside an iframe the script does nothing at all: the adapter of the top page
already reaches into same-origin iframes.

## Try it without a camera

    python adapter\dev_server.py

Open http://localhost:8000/demo.html in Chrome and click once. A scripted
hand clicks Button 1, drags Box 1 into the drop zone, clicks Button 2, and a
second hand appears (dimmed: mode "first"). The log on the right shows every
event the page receives. With the real tracker instead, stop `dev_server.py`,
start `python main.py`, and open `demo.html` from the file system.
Add `?debug` to the URL to always show the connection badge.

## Tests

    pip install -r adapter/requirements-test.txt
    python -m playwright install chromium
    python -m pytest adapter/tests -v

Headless Chromium loads `demo.html` (and small test pages) and a scripted
sender plays the hands. Without Playwright installed the tests are skipped.

## Checking the real games

    python adapter\check_games.py --games "C:\path\to\games"

Local only, not in CI: the games belong to the game team. They are read,
never copied or changed. For every game, one at a time (a failing game does
not stop the others), it loads the game without and then with the adapter
(injected by Playwright), lists the elements with click/pointer listeners,
dwells on up to 10 of them with a scripted hand (following the screens they
open), grabs and drags elements that look draggable, looks into iframes,
and tries two hands at once in mode `"all"`.

Options: `--only NAME` (games whose file name contains NAME), `--headed`
(watch it), `--out DIR`, `--dwell-ms` (default 400). The circles game gets
`localStorage["dawaer.settings"] = {"input":"mouse"}` first, so it does not
ask for the camera.

The output goes to `adapter/reports/<time>/` (git-ignored, because the
screenshots show the games: never commit them): `report.md`, `results.json`
and before/after screenshots of every probe. In `report.md`:

- the **summary table**, one row per game: *Loads*; *New errors* (console
  errors, page errors and failed requests that appear only with the
  adapter: should be 0); *Interactive found* (visible elements over 20 px
  with listeners, on all screens reached); *Covered by dwell* (of those not
  hidden under something else, how many a dwell would click); *Dwell
  worked* (probes where the page reacted: a listener on or around the
  element fired, navigation, or clearly more DOM/class changes than when
  idle); *Drag events reached* (pointermove and pointerup reached the page;
  it does not judge whether the game accepted the move); *Iframe*; *Two
  hands*;
- a **section per game**: the elements a dwell would miss, with selector,
  size, position and why; the probes with links to their screenshots;
- **recommended changes**: adapter fixes, `data-hand-ignore` /
  `cursor: pointer` requests for the game team, and `blockedZones` for
  controls in the corners. A "no reaction" can also mean the game was
  still talking (most games wait for their narration): look at the
  screenshots before changing anything.

## Known limits

- **Synthetic events are not trusted** (`event.isTrusted` is false). A game
  that checks it ignores the adapter. Browsers also don't unlock audio,
  fullscreen or clipboard for them; hence the start screen.
- **CSS `:hover` and `:active` don't react** to the adapter's pointer. The
  dot and ring show where the hand is instead.
- **Cross-origin iframes** can't receive events (a console warning, once).
- **Listeners inside iframes are not seen** (the adapter does not run there),
  so there only the cursor and tag rules make elements clickable.
- **Listeners added before the adapter loaded** are not seen: load it first.
- **Text fields:** a tap does not focus or type into inputs in a useful way.
  Games for the table should not need typing.
- **One real click (or key) is needed** at the start, for the sound.
- Only pointer events: games that listen only to `touchstart`/`touchmove` or
  to mouse events won't react.
