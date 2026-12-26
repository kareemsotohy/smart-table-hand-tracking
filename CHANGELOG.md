# Changelog

## v1.0.0: handover release

The first complete release, handed over to the game team. What was and was
not tested: [docs/status.md](docs/status.md).

### Hand tracker (`main.py`)

- Video sources: webcam (DirectShow first on Windows, reconnects for
  `reconnect_seconds`), video file (`realtime` or `every_frame`), network
  camera over RTSP/HTTP(S) (newest frame only, reconnects with growing waits,
  empty frames while down, password hidden in all output).
- Hand detection with the MediaPipe Hand Landmarker (21 points per hand, up to
  8 hands), restricted to a table area (`roi`) with full-frame output
  coordinates; duplicate detections removed.
- Stable hand IDs (Hungarian matching on palm positions); IDs never reused; a
  hand missing more than 300 ms gets a new ID.
- One Euro smoothing of the index fingertip, with tuned defaults.
- Hold-to-select events: `hold_start`, `select`, `hold_cancel`, per hand.
- WebSocket server (`ws://localhost:8765`): message format version 1
  (`frame` and `event`), any number of games, slow games skip frames but never
  events, clean shutdown (close code 1001).
- Preview window (points, IDs, raw and smoothed fingertip, FPS, connected
  games, roi, DISCONNECTED banner) and periodic timing statistics.
- `config.yaml` with every value checked on start; reference in
  [docs/config-reference.md](docs/config-reference.md).

### Browser adapter (`adapter/`)

- `hand-adapter.js`: hands become touch pointer events in existing browser
  games: dwell to click, `grab`/`release` to drag, modes `first`/`all`,
  `select` tap mode, blocked zones, per-element `data-hand-ignore` and
  `data-hand-dwell`, same-origin iframes, start screen for audio unlock.
- Four-point calibration (Ctrl+Alt+C) with a check grid, stored per origin,
  export/import; hands off the table are ignored.
- `dev_server.py`: demo with scripted hands; serves a games folder from one
  origin and inserts the adapter without changing the files; per-game options.
- `check_games.py`: checks the real games with scripted hands (local only).

### Setup and handover

- `start_table.bat`: checks the setup, then starts the tracker and optionally
  the game server.
- `scripts/check_setup.py`: Python version, venv, packages, config, model
  checksum, camera/video/network source, ports, games folder.
- `scripts/download_model.py`: checks the model's SHA-256 and downloads it
  from Google's model storage if missing or damaged.
- Everything pinned: `requirements.txt` + `constraints.txt` (all indirect
  packages), GitHub Actions by commit and runner image.
- Docs: README quick start, [integration guide](docs/integration-guide.md),
  [operator guide](docs/operator-guide.md), [status](docs/status.md),
  [architecture](docs/architecture.md), [config reference](docs/config-reference.md),
  [open questions](docs/open-questions.md), [message format](docs/message-format.md),
  [camera setup](docs/camera-setup.md), [test protocol](docs/test-protocol.md).
- MIT licence; [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Tools

- `scripts/fake_tracker.py` and `fake_game.py`: build and check a game without
  a camera.
- `scripts/roi_picker.py`, `scripts/tune_smoothing.py`,
  `scripts/benchmark_hands.py`, `scripts/replay_actions.py`.
- Evaluation: `scripts/record_video.py`, `scripts/evaluate.py` (metrics and a
  report against the targets), `scripts/delay_counter.py` (manual delay
  measurement), test protocol S1-S9.

### Not included

- Pinch detection: `grab` and `release` are reserved in the format but never
  sent by the tracker.
- Measurements on the real table: no evaluation report exists yet.
- Hover support in the adapter.
