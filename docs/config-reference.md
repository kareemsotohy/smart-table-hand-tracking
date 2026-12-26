# Config reference: config.yaml

Every key the tracker reads from `config.yaml`, generated from the config
loader (`config.py`) and checked by `tests/test_config_reference.py`: the test
fails if a key is missing here, listed here but unknown to the loader, or
has a different default.

- **Required** keys must be in the file. The value shown is the one shipped
  in `config.yaml`.
- **Optional** keys may be left out; they then get the default shown.
- An unknown key, a wrong type or a value out of range stops the tracker with
  a message that names the key (`python scripts/check_setup.py` shows the same).
- Paths (`model_path`, a video file in `source`) are relative to the folder of
  `config.yaml`.
- Another file: `python main.py --config other.yaml`.

## Video source

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `source` | integer or text | required (shipped: `0`) | webcam index 0 or more; a video file path; an `rtsp://`, `rtsps://`, `http://` or `https://` URL | Where the images come from. `0` is the first webcam. A URL may contain a password; it is hidden in all output |
| `width` | integer | required (shipped: `1280`) | 1 or more | Requested camera width in pixels. Cameras only; the camera may use another size (one warning) |
| `height` | integer | required (shipped: `720`) | 1 or more | Requested camera height in pixels. Cameras only |
| `fps` | integer | required (shipped: `30`) | 1 or more | Requested camera frame rate. Cameras only; `record_video.py` writes files at this rate |
| `video_mode` | text | `realtime` | `realtime`, `every_frame` | Video files only. `realtime`: at the video's own speed, late frames skipped (like a camera). `every_frame`: every frame, as fast as possible |
| `reconnect_seconds` | number | `3.0` | 0 or more | Webcam only: how long to try to reconnect after the camera is lost, then stop with a message |
| `reconnect_initial_ms` | integer | `500` | 1 or more | Network camera: first wait before reconnecting after the stream drops; doubles each time |
| `reconnect_max_ms` | integer | `5000` | 1 or more, not less than `reconnect_initial_ms` | Network camera: longest wait between reconnect attempts. It never gives up; empty frames are sent meanwhile |
| `roi` | `{x, y, w, h}` | `{x: 0, y: 0, w: 1, h: 1}` | numbers 0-1; `w`, `h` more than 0; `x + w` and `y + h` at most 1 | The table area in the camera image (0-1 from the top left). Only this part goes to the hand detector. Draw it with `python scripts/roi_picker.py`. Positions sent to games stay full-image coordinates |

## Hand detection and tracking

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `max_hands` | integer | required (shipped: `4`) | 1-8 | Most hands to look for at once. More is slower |
| `model_path` | text (path) | required (shipped: `models/hand_landmarker.task`) | a file path, not empty | The MediaPipe hand model. Check or restore it with `python scripts/download_model.py` |

## Smoothing

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `smoothing_enabled` | true/false | `true` | `true`, `false` | Steady the fingertip with a One Euro filter. `false`: raw points |
| `smoothing_min_cutoff` | number (Hz) | `1.0` | more than 0 | Smoothing when still. Lower: steadier, but slow movements lag more |
| `smoothing_beta` | number | `10.0` | 0 or more | How fast smoothing lets go when the finger moves. Higher: less lag, more jitter while moving |
| `smoothing_d_cutoff` | number (Hz) | `1.0` | more than 0 | Smoothing of the speed estimate; rarely needs changing |
| `smoothing_reset_ms` | integer (ms) | `300` | 0 or more | A hand missing this long restarts at its new position instead of gliding there. Must be longer than the time between two frames (warning otherwise) |

Tune the smoothing live: `python scripts/tune_smoothing.py`.

## Hold-to-select events

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `actions_enabled` | true/false | `true` | `true`, `false` | Send `hold_start`, `select` and `hold_cancel` events. `false`: only frames; the game does its own logic |
| `hold_seconds` | number (s) | required (shipped: `1.0`) | more than 0 | Fingertip held still this long: `select` |
| `hold_radius` | number | required (shipped: `0.03`) | more than 0, at most 1 | How far the fingertip may move during a hold, in 0-1 image coordinates |
| `hold_start_ms` | integer (ms) | `200` | 0 or more, less than `hold_seconds` | Fingertip still this long: `hold_start` (a game can start a progress ring) |
| `hold_grace_ms` | integer (ms) | `300` | 0 or more | A hold survives the hand missing this long. Must be longer than the time between two frames (warning otherwise) |

## WebSocket server

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `host` | text | `127.0.0.1` | an address, not empty | Where games may connect from. `127.0.0.1`: this computer only. `0.0.0.0`: also other computers on the network (allow the port in Windows Firewall) |
| `port` | integer | required (shipped: `8765`) | 1-65535 | The WebSocket port games connect to (`ws://localhost:8765`) |

## Preview and statistics

| Key | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `preview` | true/false | `true` | `true`, `false` | Show the camera preview window. `main.py --no-preview` overrides it |
| `stats_interval_seconds` | number (s) | `5.0` | 0 or more | Print FPS and timing this often; `0` = never. `main.py --stats-interval` overrides it |

## Not in config.yaml

These are set elsewhere:

- **Adapter options** (dwell time, mode, blocked zones, calibration): in the
  game page or in `dev_server.py --config`, see
  [adapter/README.md](../adapter/README.md#options).
- **Evaluation options** (`--max-hands`, `--roi`, `--realtime`): arguments of
  `scripts/evaluate.py`, see [test-protocol.md](test-protocol.md).
