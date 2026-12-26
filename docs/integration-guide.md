# Integration guide: connecting games to the hand tracker

For the game team's developers. The tracker (`python main.py`, or
`start_table.bat`) watches the table with a camera and sends, about 15-30
times a second, where each hand's index fingertip is, plus an event when a
finger is held still. There are two ways to use it:

| | (A) Browser adapter | (B) Direct WebSocket |
|---|---|---|
| For | Existing browser games that work with touch | Any game or engine that can open a WebSocket |
| Change to the game | One `<script>` line, or none (served through `dev_server.py --games`) | Code that reads JSON messages |
| Clicks | Built in: rest a finger on a button (dwell) | You decide: use the `select` event, or your own logic |
| Calibration | Built in (Ctrl+Alt+C) | You map camera coordinates to your screen |

This is an input device for a game. It does not diagnose, treat or assess
any child. Video is processed locally; nothing is sent over the internet.

What works and what was never tested: [status.md](status.md). Setting up the
table on the day: [operator-guide.md](operator-guide.md).

## The messages in short

Full contract: [message-format.md](message-format.md). Examples:
[`contracts/`](../contracts/).

- The tracker is a WebSocket server at `ws://localhost:8765` (port: `port`
  in `config.yaml`; from another computer see [Other computers](#games-on-another-computer)).
  No login, no path. Every message is one JSON object.
- **`frame`**, for every camera image, also with no hands:
  `{"type": "frame", "version": 1, "timestamp_ms": 152340, "hands": [{"id": 1, "x": 0.42, "y": 0.63, "confidence": 0.94}]}`
- **`event`**, once when something happens:
  `{"type": "event", "version": 1, "timestamp_ms": 153400, "name": "select", "hand_id": 1, "x": 0.42, "y": 0.63}`
- `x`, `y`: the index fingertip, 0-1 in the **camera image**, `(0, 0)` top
  left, not mirrored. Not screen coordinates: see [Calibration](#calibration).
- `id`: stays the same while the hand is seen; never reused. A hand missing
  for more than 300 ms comes back with a new ID.
- Read every waiting message each update: use the newest `frame`, handle every
  `event`. Ignore unknown `type`s and event names. Reconnect every second if
  the connection drops; forget all hands on reconnect.

### The events and how to use them

| Event | Sent when | Use it to |
|---|---|---|
| `hold_start` | A fingertip has stayed on one spot for 0.2 s (`hold_start_ms`) | Show a progress ring at `x`, `y` that fills over the remaining 0.8 s |
| `select` | The fingertip has stayed for 1 s (`hold_seconds`) | Act: press the button under `x`, `y`. Remove the ring |
| `hold_cancel` | The finger moved away (or the hand was lost) after `hold_start`, before `select` | Remove the ring; do nothing |
| `grab` | **Not sent in v1.0.0** (no pinch detection). Reserved: a hand starts holding something | Start a drag at `x`, `y` |
| `release` | **Not sent in v1.0.0.** Reserved: the hand lets go | Drop at `x`, `y` |

Every `hold_start` is followed by exactly one `select` or `hold_cancel` for
the same `hand_id` (unless the connection drops). Each hand has its own hold,
so several children can select at once. A game that wants its own rules can
set `actions_enabled: false` and use only the positions.

**Drag and drop:** because the tracker does not detect a pinch, it never
sends `grab`/`release`. With the real tracker, drag and drop does not happen
on its own in v1.0.0. Options for a game that needs it:
- design the interaction as two selects (select the item, then select the
  place), which works with what the tracker sends today; or
- move an item while a hand "holds" it by your own rule from the frames (for
  example: after a `select` on the item, it follows that hand's `id` until the
  next `select`).
If pinch detection is added later, `grab`/`release` arrive in the format
described here, and both the adapter and games written for them work
unchanged.

## (A) Browser adapter

`adapter/hand-adapter.js` turns hands into the pointer events a finger on a
tablet produces (`pointerType: "touch"`), so a touch game runs unchanged. The
full reference is [adapter/README.md](../adapter/README.md); this section is a
summary that does not replace it.

### Add it

Either serve the games through the dev server, which inserts the script into
every page without changing the files (recommended, see [One origin](#serving-all-games-from-one-origin)):

    .venv\Scripts\python.exe adapter\dev_server.py --games "C:\path\to\games"

or copy `hand-adapter.js` next to the game's HTML file and put this line
**first in `<head>`**, before the game's own scripts:

```html
<script src="hand-adapter.js"></script>
```

With options as data attributes:

```html
<script src="hand-adapter.js" data-mode="all" data-dwell-ms="900"
        data-blocked-zones='[{"x": 0, "y": 0.88, "w": 0.09, "h": 0.12}]'></script>
```

On load, a dark screen says "Click or press a key to start": one real click
(or key) is needed for the game's sound; then the hands take over.

What a hand does: resting the fingertip on something clickable for
`dwellMs` (0.7 s) sends a tap (`pointerdown`, `pointerup`, `click`); a
`grab` ... `release` sends a drag (`pointerdown`, `pointermove`s,
`pointerup`); moving without grabbing sends nothing (as a finger above a
tablet). A ring around the hand's dot fills while a dwell click is coming.

### Options

Set them in any of these ways (later ones win):

```html
<script>window.HandAdapterConfig = { mode: "all", dwellMs: 900 };</script>
<script src="hand-adapter.js" data-mode="all" data-dwell-ms="900"></script>
<script>HandAdapter.configure({ dwellMs: 900 });</script>
```

`data-*` names are the option names in kebab case (`dwellMs` -> `data-dwell-ms`;
`blockedZones` takes JSON). A bad value is ignored with a console warning.

Copied from [adapter/README.md](../adapter/README.md#options):

| Option | Default | Meaning |
|---|---|---|
| `url` | `"ws://localhost:8765"` | The tracker's WebSocket address |
| `mode` | `"first"` | `"first"` or `"all"`, see above |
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

`mode`: `"first"` (only the hand that appeared first controls the page;
others get a dimmed dot) or `"all"` (every hand is its own pointer,
multi-touch). `tap`: `"dwell"` (the adapter clicks after `dwellMs`) or
`"select"` (the tracker's `select` event taps).

Per element:

| Attribute | Effect |
|---|---|
| `data-hand-ignore` | Never dwell-clicked (also its children) |
| `data-hand-dwell="300"` | This element's dwell time in ms |

### Avoiding the hidden researcher corners (blockedZones)

The games open a hidden researcher panel after a long press in a screen
corner. A child's hand resting in that corner would open it. Block the
corner so the adapter sends no events there:

| Game | Researcher corner (1.4 s press) | `blockedZones` |
|---|---|---|
| Animals (`zoo-story2-...html`) | meant as top-right, about 12 % x 12 %; **but the code reacts at the top-left**: block the top-left until the game team confirms | `[{"x": 0, "y": 0, "w": 0.12, "h": 0.12}]` |
| Toy shop (`toyshop...html`) | bottom-left, about 9 % x 12 % | `[{"x": 0, "y": 0.88, "w": 0.09, "h": 0.12}]` |

Without touching the game files, put them in a JSON file and start the dev
server with `--config adapter-config.json`:

```json
{
  "*": {"dwellMs": 800},
  "zoo-story2-trough-5cfd9642 (1).html": {"blockedZones": [{"x": 0, "y": 0, "w": 0.12, "h": 0.12}]},
  "toyshop (1).html": {"blockedZones": [{"x": 0, "y": 0.88, "w": 0.09, "h": 0.12}]}
}
```

`"*"` applies to every game; a file's own entry is added on top. Whether the
corners should be blocked at all is an [open question](open-questions.md).

Besides the long-press corners, most games have small buttons near the
corners (home, pause, help, replay, speaker, lock) that a resting hand could
press. Run `.venv\Scripts\python.exe adapter\check_games.py --games "C:\path\to\games"`:
its report (in `adapter/reports/`, git-ignored because it has screenshots of
the games) lists each one with a ready `blockedZones` rectangle.

### Serving all games from one origin

    .venv\Scripts\python.exe adapter\dev_server.py --games "C:\path\to\games"

serves the folder at http://localhost:8000/games/ (a list of the games) and
inserts the adapter into every HTML page it sends; the files on disk are not
changed. `start_table.bat "C:\path\to\games"` starts it for you (in PowerShell:
`.\start_table.bat ...`).

Why one server: **the calibration is stored per origin** (in the browser's
`localStorage`). All games on `http://localhost:8000` share one calibration,
so the operator calibrates once. Games opened as files (`file:///...`) may
each need their own calibration, or lose it, depending on the browser.

### Calibration

The camera sees the table from above, maybe rotated or mirrored relative to
the projected screen. Calibration finds where the screen is in the camera
image, so the dot is right under the finger. Steps for the operator (no
programming needed):

1. Start the tracker and the game server (`start_table.bat "C:\path\to\games"`).
2. Open any game from http://localhost:8000/games/ in Chrome and click once on
   the start screen.
3. Press **Ctrl+Alt+C**. A yellow cross appears in the **top-left** corner of
   the screen.
4. Put **one** finger on the cross and hold it still until the ring is full
   (1.5 s). Keep other hands off the table.
5. Do the same on the crosses at the **top-right**, **bottom-right** and
   **bottom-left**.
6. "Calibration saved" appears. Every game on the server now uses it.
7. Check it: open a game with `?calibrate=test` added to the address. A grid
   and a dot for every hand appear. Move a finger around: the dot should stay
   under it everywhere. Press Esc to close.

While calibrating: Space takes the current position at once, Backspace goes
back one corner, Esc cancels (the old calibration stays). Calibrate again
whenever the camera, the projector or the screen resolution changes.

### Kiosk mode

Run the games in Chrome in full screen, without browser bars, with sound
allowed without a real click:

    "C:\Program Files\Google\Chrome\Application\chrome.exe" --kiosk --autoplay-policy=no-user-gesture-required "http://localhost:8000/games/toyshop (1).html"

`--autoplay-policy=no-user-gesture-required` lets the game play sound
without a real click; the adapter's start screen still waits for one click
while `requireStart` is on. Keep it on unless you have checked that the game
starts its sound correctly without that first real click
([adapter/README.md](../adapter/README.md#the-start-screen)). Close kiosk mode with
Alt+F4. Use the Chrome path of the table computer.

## (B) Direct WebSocket

Connect to `ws://localhost:8765` and read JSON. No library is needed in a
browser; any WebSocket client works elsewhere.

### JavaScript (browser, copy-paste)

```html
<script>
// Hand tracker client: keeps the newest hands and handles every event.
const TRACKER_URL = "ws://localhost:8765";
let hands = [];                       // newest frame: [{id, x, y, confidence}], camera 0-1

function connect() {
  const ws = new WebSocket(TRACKER_URL);
  ws.onmessage = (e) => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    if (msg.version !== 1) return;                     // a format this code does not know
    if (msg.type === "frame") {
      hands = msg.hands;                               // only the newest frame matters
    } else if (msg.type === "event") {
      onHandEvent(msg.name, msg.hand_id, msg.x, msg.y); // never skip events
    }                                                  // ignore unknown types
  };
  ws.onclose = () => { hands = []; setTimeout(connect, 1000); };  // reconnect
}

function onHandEvent(name, handId, x, y) {
  // Camera coordinates -> screen pixels. Replace with your calibration.
  const px = x * window.innerWidth, py = y * window.innerHeight;
  if (name === "hold_start") console.log("show a ring at", px, py);
  else if (name === "select") {
    console.log("select by hand", handId, "at", px, py);
    document.elementFromPoint(px, py)?.click();        // e.g. press what is there
  } else if (name === "hold_cancel") console.log("remove the ring");
  // "grab" / "release": not sent in v1.0.0; handle them if you support drag
}

function draw() {                       // your game loop: draw a cursor per hand
  for (const h of hands) { /* h.x * width, h.y * height */ }
  requestAnimationFrame(draw);
}
connect();
requestAnimationFrame(draw);
</script>
```

The browser's WebSocket delivers every message as its own `onmessage` call,
so keeping only the newest `frame` in a variable and drawing once per
animation frame is all that "read everything that is waiting" needs.

### Python

With the `websockets` package (already in `requirements.txt`):

```python
"""Prints hand positions and events from the tracker. Ctrl+C to stop."""
import json
import time

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

URL = "ws://localhost:8765"

while True:
    try:
        with connect(URL, proxy=None) as ws:
            print("connected")
            for text in ws:                       # one JSON object per message
                msg = json.loads(text)
                if msg.get("version") != 1:
                    continue
                if msg["type"] == "frame":
                    for h in msg["hands"]:
                        print(f"hand {h['id']}: x={h['x']:.2f} y={h['y']:.2f}")
                elif msg["type"] == "event":
                    print(f"EVENT {msg['name']} by hand {msg['hand_id']} at "
                          f"({msg['x']:.2f}, {msg['y']:.2f})")
    except (OSError, ConnectionClosed):
        print("tracker not reachable, retrying in 1 s")
        time.sleep(1)
```

A game loop that runs slower than the messages arrive should read all
waiting messages each update and use only the newest `frame`; see
"Read everything that is waiting" in [message-format.md](message-format.md#connection-behavior).

### Testing without a camera

    .venv\Scripts\python.exe scripts\fake_tracker.py

sends moving fake hands and `select` events in exactly this format (one hand
in a circle with a select about every 4 s, a second hand that comes and goes).
`.venv\Scripts\python.exe fake_game.py --view` shows and checks what a game
receives.

### Calibration for direct clients

The tracker sends camera coordinates. If the camera is not exactly aligned
with the projected screen, map them yourself: show four markers near the
screen corners, record where the fingertip is (camera `x`, `y`) on each, and
compute a perspective transform (homography) from the four camera points to
the four screen points. `adapter/hand-adapter.js` (functions `homography` and `applyHomography`) is a
working example in plain JavaScript.

### Games on another computer

Set `host: 0.0.0.0` in `config.yaml` on the tracker computer, restart the
tracker, allow port 8765 in Windows Firewall, and connect to
`ws://<tracker computer's IP address>:8765`. Both computers must be on the
same network.

## If something does not work in a game

| Problem | What to change in the game (or the adapter options) |
|---|---|
| A button is not clicked by dwelling | Give it `cursor: pointer` in CSS, make it a `<button>`, or make sure its `click`/`pointerdown` listener is added after the adapter loads (adapter first in `<head>`). `HandAdapter.inspect(element)` in the console says why |
| Something is clicked that should not be (background, decoration, a panel) | Add `data-hand-ignore` to it |
| A button needs a quicker or slower dwell | `data-hand-dwell="400"` on that element |
| Children miss small targets | Make targets at least about **5 % of the screen** wide and high (about 100 px on a 1920-wide projection), with space between them. The fingertip position is never exact |
| The game uses hover (tooltips, menus that open on hover, `:hover` styles that matter) | Hover is not supported: make the action happen on tap/click instead |
| The game listens only to `touchstart`/`touchmove` or mouse events | Listen to pointer events (`pointerdown`, `pointermove`, `pointerup`, `click`) |
| The game checks `event.isTrusted` | Remove that check for pointer events |
| Content in an iframe from another origin | Serve it from the same origin, or move it into the page |
| A hidden corner or long-press panel opens by accident | `blockedZones` for that area |
| Drag and drop | Not available with the real tracker in v1.0.0 (no `grab`/`release`); use two selects, see [Drag and drop](#the-events-and-how-to-use-them) |

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| No hands detected (no dots, preview shows no hand points) | Camera not seeing the table, too dark, glare, hands too small in the image, wrong `source` | Look at the preview window. Run `scripts\check_setup.py`. Add light, avoid projector glare on the hands, set the table area (`scripts\roi_picker.py`), raise the resolution. Badge "tracker silent"/"connecting": the tracker is not running or the `url` is wrong |
| Jittery cursor | Camera noise, low light, auto-exposure | More light; turn off auto-exposure; lower `smoothing_min_cutoff` (`scripts\tune_smoothing.py`); larger targets |
| Delay (cursor lags behind the finger) | Low FPS, network camera delay, too much smoothing, slow game loop | Check FPS in the preview (`stats` lines in the tracker window). Set the roi, lower `max_hands` to what is needed; for a network camera use a lower resolution or its sub-stream; raise `smoothing_beta`. A direct client must read all waiting messages each update. Measure: [test-protocol.md](test-protocol.md#measuring-the-end-to-end-delay) |
| The dot is in the wrong place on the screen | Not calibrated, or the camera/projector moved | Calibrate (Ctrl+Alt+C). Check with `?calibrate=test`. Make sure the camera image is not mirrored by a camera app |
| Nothing clicks | Start screen not clicked, element not clickable, hand in a blocked zone, `mode: "first"` and another hand controls | Click once on the start screen. `HandAdapter.inspect(element)`. Check `blockedZones`. Only the first hand controls in mode `"first"`: lift the other hands, or use `mode: "all"` |
| Drag does not work | The tracker sends no `grab`/`release` in v1.0.0 | Expected. See [Drag and drop](#the-events-and-how-to-use-them) |
| Camera disconnects | USB cable or power saving; network camera on a weak network | Webcam: another USB port, no USB hub, turn off USB power saving; the tracker retries for 3 s (`reconnect_seconds`), then stops: start it again. Network camera: it reconnects on its own (the preview shows DISCONNECTED meanwhile); check the network and the camera's power |
