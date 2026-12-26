# Architecture

How the hand tracker is built, as of v1.0.0. What works and what was tested:
[status.md](status.md). How games connect: [integration-guide.md](integration-guide.md).

**Owners:** Zyad and Amr. **Cost:** free and open source. **Licence:** MIT.

## 1. Scope

| In scope (this repository) | Out of scope (others) |
|---|---|
| Find hands in a camera image, give each a stable ID and an index-fingertip position | Table, projector and camera hardware |
| Steady the fingertip; hold-to-select events | Game design, graphics and sound |
| Send positions and events to games over WebSocket (JSON) | Testing with children (game team, with parents' consent) |
| A browser adapter that turns hands into touch events for existing web games, with calibration | Any diagnosis, treatment or assessment of children: this is a game input device only |
| Tools to check the setup, record test videos and evaluate them | |

Video is processed in memory on the computer that runs the tracker. Nothing
is sent over the internet, and no images or video are stored, unless a
developer runs `scripts/record_video.py` on purpose.

## 2. Where it fits

```mermaid
flowchart LR
    CAM["Camera above the table<br/>(webcam or network camera)"] --> TR["Hand tracker<br/>main.py (this repo)"]
    TR -->|"JSON over WebSocket<br/>ws://localhost:8765"| AD["Browser adapter<br/>adapter/hand-adapter.js"]
    TR -->|"JSON over WebSocket"| GD["Game reading the<br/>WebSocket directly"]
    AD -->|"touch pointer events"| WG["Existing browser game<br/>(game team)"]
    WG --> PROJ["Projector + table<br/>(game team)"]
    GD --> PROJ
```

## 3. Pipeline

```mermaid
flowchart TD
    A["1. Capture<br/>capture.py: newest frame of a webcam or network camera, or a video file"] --> B["2. Hand detection<br/>detector.py: crop to the table area (roi), MediaPipe Hand Landmarker, 21 points per hand, back to full-frame coordinates"]
    B --> C["3. Tracking<br/>tracker.py: ID per hand (Hungarian matching), never reused"]
    C --> D["4. Smoothing<br/>smoothing.py: One Euro filter on the index fingertip"]
    D --> E["5. Mapping<br/>mapping.py: 0 to 1, clamped, not mirrored"]
    E --> F["6. Actions<br/>actions.py: hold_start / select / hold_cancel"]
    E --> G["7. Publisher<br/>publisher.py: WebSocket server"]
    F --> G
    G -->|"frame + event messages (messages.py)"| GAME["Games, adapter,<br/>fake_game.py for testing"]
    C -.-> H["Preview window<br/>debug_view.py: points, IDs, raw and smoothed tip, FPS, roi"]
    E -.-> H
```

`pipeline.py` runs these steps for one frame at a time (`Pipeline.step()`)
and keeps the timing statistics; `main.py` reads the config and arguments,
builds the components, loops and shuts down. `config.py` loads and checks
`config.yaml` ([config-reference.md](config-reference.md)).

- A `frame` message is sent for every processed frame, also with no hands;
  events follow in the order `ActionDetector` returns them. Games and actions
  get the same mapped positions, so an event is where the game saw the finger.
- Timestamps come from `capture.py` (0 at the first frame).
- When a video file ends, one last empty frame is sent, the server closes
  every connection (code 1001) and the program exits with code 0.
- **Table area:** the detector gets only the `roi` rectangle of the image;
  landmarks are converted back to full-frame coordinates right after detection
  (`detector.crop_to_frame`). Hands whose fingertip is outside the roi are
  dropped. Everything after the detector stays in full-frame camera
  coordinates.
- **Network cameras** (`rtsp://`, `http(s)://`) are read in a background
  thread that keeps the newest frame and reconnects with growing waits. While
  the stream is down, the source returns frames without an image: detection
  is skipped and games get empty frames. Details: [camera-setup.md](camera-setup.md).
- **Calibration** (where the screen is in the camera image) is not in the
  tracker. The browser adapter does it from four points (a perspective
  transform) and stores it per web origin. Games reading the WebSocket
  directly get camera coordinates and must map them themselves
  ([integration-guide.md](integration-guide.md)).

## 4. Components

| # | Component | What it does | Choice and reason |
|---|---|---|---|
| 1 | Capture (`capture.py`) | Reads the newest frame, drops old ones; webcam, video file or network stream; reconnects | OpenCV (with its bundled FFmpeg for files and streams) |
| 2 | Detection (`detector.py`) | Finds up to `max_hands` hands and 21 points on each, in the roi; removes duplicate detections of one hand | MediaPipe Hand Landmarker, VIDEO mode: pretrained, real time, Apache-2.0 |
| 3 | Tracking (`tracker.py`) | Keeps "hand 1" as "hand 1" across frames; a hand missing more than 300 ms gets a new ID | Smallest total palm distance (Hungarian algorithm): MediaPipe gives no persistent ID |
| 4 | Smoothing (`smoothing.py`) | Stops the index fingertip from shaking | One Euro filter per hand: smooth when slow, responsive when fast |
| 5 | Mapping (`mapping.py`) | Smoothed hands -> game hands (id, x, y, confidence) | Whole image = 0 to 1, clamped, not mirrored |
| 6 | Actions (`actions.py`) | Positions -> hold-to-select events | Simple rules on time and distance: easy to debug, no training data |
| 7 | Publisher (`publisher.py`, `messages.py`) | Sends results to every connected game | WebSocket + JSON: any engine can read it. Slow games skip frames, never events |
| 8 | Preview (`debug_view.py`) | Window with points, IDs, fingertips, FPS, roi | OpenCV drawing |
| 9 | Browser adapter (`adapter/hand-adapter.js`) | Hands -> touch pointer events (dwell click, drag), calibration, blocked zones | Plain JavaScript, no build, no dependencies |

### Smoothing

Order: tracker -> `HandSmoother.update(timestamp_ms, hands)` -> `map_hands(...)`.
Only the index fingertip (landmark 8) is smoothed, with one One Euro filter
pair per hand id. Its cutoff frequency rises with speed:
`cutoff = min_cutoff + beta * |speed|` (speed in 0-1 units per second).

- Time is the frame's `timestamp_ms`, not the wall clock. A sample not newer
  than the hand's last one is ignored.
- A hand missing for more than `smoothing_reset_ms` restarts at its new raw
  position instead of gliding there. Filters of hands gone that long are deleted.
- `smoothing_enabled: false` passes the points through unchanged.

How the defaults were chosen (**generated data only, not camera data**): a
grid search on generated fingertip paths with noise of standard deviation
0.003 (about 4 px on a 1280-wide image), averaged over 5 random seeds,
`d_cutoff` 1.0. "Jitter left" is the standard deviation of a still point
after smoothing, compared with before. "Lag" is how far the smoothed point
is behind a finger moving at a constant speed (0.3 or 1.0 image widths per
second). "Settle" is the time until the point stays within 0.01 of the target
after a sudden jump of 0.3.

| FPS | min_cutoff | beta | Jitter left | Variance left | Lag at 0.3/s | Lag at 1.0/s | Settle |
|---|---|---|---|---|---|---|---|
| 30 | 1.0 | 10 (default) | 30 % | 9 % | 25 ms | 11 ms | 67 ms |
| 15 | 1.0 | 10 (default) | 43 % | 18 % | 32 ms | 14 ms | 67 ms |
| 30 | 0.5 | 10 | 24 % | 6 % | 27 ms | 11 ms | 67 ms |
| 30 | 1.0 | 3 | 27 % | 7 % | 50 ms | 25 ms | 113 ms |
| 30 | 1.0 | 40 | 41 % | 17 % | 9 ms | 3 ms | 33 ms |
| 30 | 1.0 | 0 (no speed adaptation) | 26 % | 7 % | 151 ms | 152 ms | 587 ms |

Real camera noise differs: tune on the table with
`python scripts\tune_smoothing.py`. `tests/test_smoothing.py` checks the
same measures with looser bounds.

## 5. Output contract

The full contract is [message-format.md](message-format.md); example messages
are in [`contracts/`](../contracts/).

```json
{"type": "frame", "version": 1, "timestamp_ms": 152340,
 "hands": [{"id": 1, "x": 0.42, "y": 0.63, "confidence": 0.94}]}
{"type": "event", "version": 1, "timestamp_ms": 153400,
 "name": "select", "hand_id": 1, "x": 0.42, "y": 0.63}
```

Event names: `hold_start`, `select`, `hold_cancel` (sent); `grab`, `release`
(reserved: not sent by v1.0.0, there is no pinch detection).

## 6. Runtime sequence

```mermaid
sequenceDiagram
    participant C as Camera
    participant S as Hand tracker
    participant G as Game (or adapter)
    G->>S: connect (WebSocket)
    loop every frame
        C->>S: image
        S->>S: detect, track, smooth, map, actions
        S->>G: frame message (also with no hands)
        opt finger held still
            S->>G: hold_start, then select event
        end
    end
    opt video file ends, or the tracker stops
        S->>G: empty frame, then close (1001)
    end
```

## 7. Hold-to-select logic

A camera above the table cannot tell a touch from a hover, so selection is
based on time. Code: `actions.py` (`ActionDetector`), a pure module: it gets
each frame's `timestamp_ms` and the hands (id, x, y) and returns events.

- Each hand id has its own state, so two hands can select at the same time.
- A hold starts at an **anchor point** (where the finger is when the hand
  appears or when it leaves the previous circle) and lasts while the finger
  stays within `hold_radius` of the anchor (Euclidean distance in 0-1 image
  coordinates, so on a 16:9 image the circle is a little wider than tall).
- `hold_start` after `hold_start_ms`, `select` after `hold_seconds`, each
  once per hold. `select` is at the average fingertip position during the
  hold; `hold_start` and `hold_cancel` are at the anchor point.
- `hold_cancel` only if `hold_start` was sent and the hold breaks before the
  select. After a select the finger must leave the circle.
- A hand missing for up to `hold_grace_ms` keeps its hold.
- `actions_enabled: false` turns events off; games then use the positions.

```mermaid
stateDiagram-v2
    [*] --> Waiting: hand appears (anchor set)
    Waiting --> Waiting: finger leaves radius (new anchor)
    Waiting --> Holding: still for hold_start_ms / send hold_start
    Holding --> Waiting: finger leaves radius / send hold_cancel, new anchor
    Holding --> Selected: still for hold_seconds / send select
    Selected --> Selected: finger stays in radius (no second select)
    Selected --> Waiting: finger leaves radius (new anchor)
    Waiting --> Missing: hand not seen
    Holding --> Missing: hand not seen
    Selected --> Missing: hand not seen
    Missing --> Waiting: back within hold_grace_ms (hold continues)
    Missing --> [*]: gone longer than hold_grace_ms / hold_cancel if hold_start was sent
```

"Missing" keeps the state the hand had before; the diagram returns to
Waiting for simplicity. `python scripts\replay_actions.py` shows the events
for a generated scenario.

## 8. Code structure

```
smart-table-hand-tracking/
├── start_table.bat        # checks the setup, starts the tracker (and the game server)
├── main.py                # config, arguments, setup, loop, shutdown
├── config.yaml            # all settings (docs/config-reference.md)
├── config.py              # loads and checks config.yaml
├── pipeline.py            # one frame through all steps; stats
├── capture.py             # webcam, video file, network camera
├── detector.py            # MediaPipe wrapper, roi crop
├── tracker.py             # stable IDs
├── smoothing.py           # One Euro filter on the index fingertip
├── mapping.py             # 0-1 game coordinates
├── actions.py             # hold-to-select events
├── messages.py            # builds the JSON messages
├── publisher.py           # WebSocket server
├── debug_view.py          # preview window drawing
├── fake_game.py           # test client that prints, checks or draws messages
├── evaluation.py          # labels, metrics and report for recorded videos
├── models/                # hand_landmarker.task (+ .sha256 checksum)
├── contracts/             # example messages
├── adapter/               # browser adapter, dev server, game checker, browser tests
├── scripts/               # check_setup, download_model, fake_tracker, roi_picker,
│                          # tune_smoothing, benchmark_hands, record_video, evaluate,
│                          # delay_counter, replay_actions
├── recordings/            # test videos and reports (git-ignored, except README and example labels)
├── docs/
└── tests/                 # pytest; adapter/tests has the browser tests
```

## 9. Targets and risks

The targets (20 FPS, under 150 ms from camera to message, a hand found in
95 % of frames where expected, no ID changes while a hand stays in view,
selects matched) and the open risks (small hands in a wide view, hands
rotated from 4 sides, 8 hands at once, pinch from above, lighting and
projector glare), with what has and has not been measured, are in
[status.md](status.md). How to measure them: [test-protocol.md](test-protocol.md).
