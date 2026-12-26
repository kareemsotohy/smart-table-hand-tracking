# Smart Table: Hand Tracking

A hand tracker for an interactive game table: a camera above the table
watches the players' hands, and this program sends the position of every
index fingertip, plus a "select" event when a finger is held still, to the
games over a local WebSocket. A small browser script (the adapter) lets
existing touch-based web games be played with these hands without changing
them. It is a game input device only: it does not diagnose, treat or assess
anyone, it processes video locally, sends nothing over the internet and
stores no images or video.

```
camera ──> capture ──> hand detection ──> tracking ──> smoothing ──> mapping ──> actions
           (webcam,    (MediaPipe,        (stable IDs)  (fingertip   (0-1,       (hold-to-select:
            video file, table area only)                 steady)      clamped)    hold_start, select,
            network cam)                                                          hold_cancel)
                                                                  │                    │
                                                                  └──> WebSocket server <┘
                                                                       ws://localhost:8765
                                                                       JSON "frame" + "event"
                                                                          │
                                         ┌────────────────────────────────┴───────────────┐
                                         v                                                v
                              browser adapter (hand-adapter.js)               your game, reading the
                              -> touch events in existing web games           WebSocket directly
```

Details: [docs/architecture.md](docs/architecture.md).

## Single-child desk prototype on macOS

Use an overhead camera and a laptop display. No projector or game files are needed for the first check.
Install Python 3.13, then run these commands from the repository root.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/check_setup.py --no-source
.venv/bin/python main.py --desk --camera 1
```

Allow camera access for your terminal or editor. Check the preview to confirm the external camera.
The camera number can change after reconnecting. The flag overrides the source for this run only.
Keep the tracker running. In a second terminal at the repository root run

```sh
.venv/bin/python adapter/dev_server.py --desk
```

1. Open [Desk check](http://localhost:8000/desk.html) in Chrome, go full screen and click once.
   Use the same browser profile, hostname and port for the games.
2. Mark a rectangle on the desk matching the display aspect ratio. Mark four points **5% inward**
   from each edge. For an 80 × 45 cm rectangle, measure 4 cm horizontally and 2.25 cm vertically
   from each corner. Do not use the outer corners for the inset targets.
3. Press **C**. Hold one fingertip still for 1.5 seconds at each matching mark in order, starting
   at top left and proceeding clockwise. Keep the other hand away. Esc cancels.
4. Move a fingertip across at least 5% of the mapped area to take control. Hold on a number for
   700 ms. Check all nine positions and press **R** to repeat. The count measures unique hits,
   not physical error. A mouse can also activate targets.
5. To switch hands, remove the active hand, wait for its dot to disappear, then move the other.
   Motion is a heuristic. Jitter or a moving second hand can still take control when unlocked.
   This is hover selection, not physical contact sensing or pinch dragging.

To serve a separate games repository, stop **only the game server** with Ctrl+C and run

```sh
.venv/bin/python adapter/dev_server.py --desk --games ../smart-table-games/games
```

Open [Games](http://localhost:8000/games/). Use trusted game files only. Standalone HTML and
one directory per game with an index.html are supported. The server injects the adapter without
editing game files. Test select-then-place for games with a tap alternative to dragging.

The desk preset assumes the default local WebSocket port 8765. The tracker detects up to two
hands. The browser controls ownership, perspective mapping and off-table rejection. Direct
WebSocket clients still receive camera coordinates for both hands. The saved calibration lives
in browser storage. Recalibrate when moving the camera, changing the playing area or switching
to a projector. Check all nine points again under projection before use.
Stop the tracker with Q in the preview and the server with Ctrl+C. The original commands and
defaults remain available below.

## Quick start (Windows)

You need Windows 10 or 11, **Python 3.13** from
[python.org](https://www.python.org/downloads/) (tick "Add python.exe to PATH";
keep the "py launcher"), and for the camera part a webcam. Commands are for
PowerShell or Command Prompt, run in the project folder.

**1. Get the code.** Unzip `smart-table-hand-tracking-v1.0.0.zip` (the
package you received, also attached to the v1.0.0 release) into a folder,
for example `C:\smart-table-hand-tracking`. With access to the GitHub
repository you can instead
`git clone https://github.com/Toza-M/smart-table-hand-tracking`. Then open a
terminal in that folder (in Explorer: right-click the folder, "Open in
Terminal").

**2. Create the virtual environment** (once):

    py -3.13 -m venv .venv

**3. Install the packages** (once, about 300 MB):

    .venv\Scripts\python.exe -m pip install -r requirements.txt

pip may end with a notice that a new pip version is available (in red in
PowerShell). That is not an error; you don't need to update pip.

**4. Check the model file.** The MediaPipe hand model is included at
`models/hand_landmarker.task`; this checks its checksum and downloads it from
Google only if it is missing or damaged:

    .venv\Scripts\python.exe scripts\download_model.py

**5. Demo without a camera.** Two terminals in the project folder. In the
first, the fake tracker (fake hands, 30 messages per second):

    .venv\Scripts\python.exe scripts\fake_tracker.py

In the second, the fake game, which shows a dot per hand and checks every
message (press `q` in its window, or Ctrl+C, to stop):

    .venv\Scripts\python.exe fake_game.py --view

Stop the fake tracker with Ctrl+C before starting the real tracker: only one
program at a time can use port 8765. The browser adapter has its own demo with
scripted hands: run `.venv\Scripts\python.exe adapter\dev_server.py`, open
http://localhost:8000/demo.html in Chrome and click once.

**6. Run on a video.** No video comes with the package (it would show
people's hands). Record one with `scripts\record_video.py` or a phone (see
[docs/test-protocol.md](docs/test-protocol.md)), or skip to step 7. Put a
top-view video of hands (team members only, never children) in `recordings\`, for example `recordings\top_view.mp4`, and
set it in `config.yaml`:

    source: recordings/top_view.mp4

then run `.venv\Scripts\python.exe main.py`. A preview window shows the hand
points; the program stops when the video ends. Games (or `fake_game.py`) can
connect meanwhile. Set `source: 0` again for the camera.

**7. Run with a camera.** With `source: 0` in `config.yaml` (the first
webcam), double-click **`start_table.bat`**, or run `.\start_table.bat` in
the terminal (PowerShell needs the `.\`). It checks Python, the venv, the
packages, the config, the model and the camera, says what to fix if
something is wrong, then starts the tracker. To also serve the games (with
the adapter inserted) at http://localhost:8000/games/:

    .\start_table.bat "C:\path\to\games"

Stop the tracker with `q` in the preview window (or Ctrl+C). The game server
runs in its own window, "Smart Table games": close it to stop it.

`scripts\check_setup.py` runs the same checks on its own. If PowerShell
refuses to run something, use Command Prompt, or see
[Troubleshooting setup](#troubleshooting-setup).

## Documentation

| For | Read |
|---|---|
| Game developers: connect a game (browser adapter or WebSocket) | [docs/integration-guide.md](docs/integration-guide.md) |
| The person setting up the table on the day | [docs/operator-guide.md](docs/operator-guide.md) |
| What works, what was tested, what was not | [docs/status.md](docs/status.md) |
| Questions the game team still has to answer | [docs/open-questions.md](docs/open-questions.md) |
| The message format (the contract) | [docs/message-format.md](docs/message-format.md), examples in [contracts/](contracts/) |
| Every `config.yaml` setting | [docs/config-reference.md](docs/config-reference.md) |
| Network camera, table area, up to 8 hands, speed benchmark | [docs/camera-setup.md](docs/camera-setup.md) |
| The browser adapter in full | [adapter/README.md](adapter/README.md) |
| Recording and evaluating test videos | [docs/test-protocol.md](docs/test-protocol.md), [recordings/README.md](recordings/README.md) |
| How it is built | [docs/architecture.md](docs/architecture.md) |
| Changes in this release | [CHANGELOG.md](CHANGELOG.md) |

## Tools

| Command (with `.venv\Scripts\python.exe`) | What it does |
|---|---|
| `main.py` | The tracker. Options: `--config FILE`, `--no-preview`, `--no-publish`, `--stats-interval SECONDS` |
| `scripts\check_setup.py` | Checks that everything is ready (exit code 1 if not) |
| `scripts\download_model.py` | Checks or restores the model file (`--check`, `--force`) |
| `scripts\fake_tracker.py` / `fake_game.py` | Fake hands / a test game, no camera needed |
| `adapter\dev_server.py` | Adapter demo; `--games PATH` serves the games with the adapter |
| `scripts\roi_picker.py` | Draw the table area in the camera image, prints the `roi:` line |
| `scripts\tune_smoothing.py` | Tune the fingertip smoothing live |
| `scripts\benchmark_hands.py` | Speed with 2/4/8 hands, with and without the table area |
| `scripts\record_video.py`, `scripts\evaluate.py`, `scripts\delay_counter.py` | Record test videos, evaluate them against the targets, measure the delay |
| `scripts\replay_actions.py` | Shows hold-to-select events for a generated scenario |

Tests: `.venv\Scripts\python.exe -m pytest` (no camera needed). The adapter's
browser tests: see [adapter/README.md](adapter/README.md#tests).

## Project status

v1.0.0, the handover release; this project is finished and not further
developed by its authors. Everything was tested with automated tests,
generated data, scripted hands and a laptop webcam, **but not on the real
table, not with the real camera and not with children**. There is no pinch
detection, so drag and drop by pinching is not available. Details and known
limitations: [docs/status.md](docs/status.md).

## Privacy

Video is processed in memory on the tracker computer and never sent over
the internet; the WebSocket only accepts games on the same computer unless
`host` is changed. No images or video are stored, except when a developer
records test videos on purpose with `scripts/record_video.py` (team members'
hands only, never children; recordings are git-ignored and must never be
committed or uploaded).

## Licence

MIT, see [LICENSE](LICENSE). Third-party software and the MediaPipe model
(Apache 2.0): [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Troubleshooting setup

- **`py` is not recognised:** Python is not installed or the py launcher was
  not selected. Install Python 3.13 from python.org.
- **"running scripts is disabled on this system"** (when activating the
  venv in PowerShell): not needed, the commands above call
  `.venv\Scripts\python.exe` directly. To activate anyway:
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
- **The camera can't be opened:** close other programs that use it (Camera
  app, Teams, Zoom), or try `source: 1`.
- **`pip install` fails behind a proxy:** set `HTTPS_PROXY` first, or install
  on another network.
- Anything else: run `.venv\Scripts\python.exe scripts\check_setup.py` and
  follow its hints.
