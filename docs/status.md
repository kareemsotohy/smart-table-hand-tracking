# Status of v1.0.0: what works, what was tested, what was not

An honest summary for the game team. This is a hand-tracking tool, an input
device for an interactive game. It does not diagnose, treat or assess any
child, and none of its numbers say anything about a child. It processes video
locally on the tracker computer, sends nothing over the internet, and stores
no images or video unless a developer runs `scripts/record_video.py` on
purpose.

## Measured on the real setup

The numbers below can only come from an evaluation report
(`recordings/reports/<timestamp>/report.md`, made by `scripts/evaluate.py` on
recordings of the table, see [test-protocol.md](test-protocol.md)). **No
evaluation report exists yet: no top-view recordings have been made.** So:

| Target | Result |
|---|---|
| At least 20 FPS processed | not measured yet |
| Under 150 ms from camera to published message | not measured yet |
| A hand detected in at least 95 % of frames where one is expected | not measured yet |
| No ID changes while a hand stays in view | not measured yet |
| Select events happen when intended | not measured yet |

| Risk | Result |
|---|---|
| (a) Small hands in a wide top view are missed | not measured yet |
| (b) Hands rotated, entering from all 4 sides | not measured yet |
| (c) 8 hands at once, and the FPS then | not measured yet |
| (d) Pinch grab/release from a camera above | not measured yet; there is no pinch detection in v1.0.0 |
| (e) Lighting changes, projector glare | not measured yet |

To fill these in: record scenarios S1-S9 with team members' hands (never
children), label them, run `python scripts/evaluate.py`, and copy the numbers
from the report.

## Works and tested with fake or scripted data only

These parts are covered by automated tests (`pytest`, and the browser tests in
`adapter/tests`; both run on every pull request) and by demos, but **not with
real hands on the real table**:

- **Message format and WebSocket server:** every message type, many games at
  once, slow games (frames skipped, events never), reconnects, shutdown.
  Tested with a real WebSocket client on this computer.
- **Tracking IDs, smoothing, hold-to-select:** with generated hand paths
  (still, moving, crossing, disappearing, 8 hands). The smoothing defaults were
  chosen on generated noise ([architecture.md](architecture.md#smoothing)),
  not on camera noise.
- **The whole pipeline:** with a scripted fake detector, and on a synthetic
  video (a moving coloured square) through the real MediaPipe detector, which
  correctly finds no hand in it.
- **Network cameras:** reconnecting and empty frames while down, with fake
  streams. No real network camera was used.
- **Browser adapter:** dwell click, drag through `grab`/`release`, modes,
  blocked zones, calibration, same-origin iframes, the start screen, in
  headless Chromium with scripted hands (`adapter/dev_server.py` sends
  `grab`/`release` in its demo; the real tracker does not).
- **The game team's 8 games** (as delivered on 2026-12-22) were checked on
  our computer, without changing them:
  - with scripted hands (`adapter/check_games.py`): every game loads, the
    adapter adds no new errors, every dwell probe made the page react, the
    draggable train cars received the drag events, and two hands at once
    reached the page in 6 games (in the other 2 the first press changes the
    screen, so they are one player at a time: keep mode `"first"`);
  - with the real tracker (webcam) and `dev_server.py --games`: the adapter
    in every game connected to the tracker and kept receiving its frames. No
    hand was on the table during this run, so clicks with real hands were not
    tried.
  Scripted hands are exact and steady; real hands are not. The shape
  adventure game requests three files from an `assets/` folder that was not
  delivered (a picture and a sound); it fails the same way without the
  adapter ([open-questions.md](open-questions.md)).
- **Setup scripts:** `check_setup.py` and `download_model.py` with mocks, and
  by hand on our development computer (camera found, model verified, real
  download checked against the checksum).
- **Evaluation toolkit:** metrics, labels and reports with synthetic data.

During development the tracker was also run by hand with a laptop webcam
facing the user (not a top view, not the table). That shows the program
works with a real camera and real hands, but it is not a measurement of the
table setup.

## Never tested

- **The real table**, its projector and the real games running on it.
- **The real camera**: its model, height, lens, resolution, frame rate,
  network and its delay.
- **Children**: no child has used the system, and no recording of children
  was made or used. Children's smaller, faster hands may be detected worse.
- **Projector glare** and coloured projected images on the hands.
- **Hands rotated from 4 sides** of the table (fingers pointing down in the
  image from the far side): MediaPipe is trained mostly on upright hands.
- **Pinch from above**: there is no pinch detection, so the tracker never
  sends `grab` or `release`. Drag and drop in games works only through other
  senders (or a future pinch detector).
- **8 real hands at once** (only generated hands and a tiled stress test).
- **Long sessions** (hours) on the table computer.
- **The end-to-end delay** with the manual method (`scripts/delay_counter.py`).

## Known limitations

Browser adapter (details in [adapter/README.md](../adapter/README.md#known-limits)):

- **Hover is not supported.** CSS `:hover` and `:active` don't react to the
  adapter's synthetic events, and there are no mouse events. Hover-only
  interactions (tooltips, menus that open on hover) can't be used.
- **Cross-origin iframes are not supported.** Content from another origin
  inside a game gets no events. Same-origin iframes work.
- **Audio needs one real click**, or Chrome started with
  `--autoplay-policy=no-user-gesture-required` (kiosk mode, see
  [integration-guide.md](integration-guide.md#kiosk-mode)). Browsers don't
  unlock sound for synthetic events; the adapter's start screen asks for that
  one click.
- Synthetic events have `isTrusted` false: a game that checks it ignores the adapter.
- Games that listen only to `touchstart`/`touchmove` or mouse events don't react.
- Listeners added before the adapter loads, and listeners inside iframes,
  are not seen: such elements need `cursor: pointer` to be dwell-clickable.
- Typing into text fields is not supported.

Tracker:

- **No pinch detection:** `grab` and `release` are reserved in the message
  format but never sent.
- **No hover vs. touch:** a camera above cannot tell whether a finger touches
  the table, so selecting is by holding still (`hold_seconds`, 1 s) or by the
  adapter's dwell (0.7 s). These times are starting values, not tuned with
  children.
- **Index fingertip only:** one point per hand is sent, not all 21.
- **IDs:** a hand missing for more than 300 ms gets a new ID; crossing hands
  may swap IDs.
- **One camera** per tracker; no multi-camera fusion.
- **Windows only** was tested (Python 3.13). Other systems may work but were
  not tried.
- **The camera image must not be mirrored** (many webcam apps mirror; the
  tracker does not). The adapter's calibration handles rotation and mirroring
  of the camera relative to the screen.
