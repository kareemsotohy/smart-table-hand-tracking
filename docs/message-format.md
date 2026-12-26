# Message format (version 1)

The hand tracking service sends hand data to the game over WebSocket.
This page is the contract between the two sides. Code that builds these
messages: [`messages.py`](../messages.py). Example messages:
[`contracts/`](../contracts/).

## Connection

- The tracking service is the WebSocket server. The game connects as a client.
- Default address: `ws://localhost:8765` (port set in `config.yaml`).
- Each WebSocket message is one JSON object (UTF-8 text).
- There are two message types: `frame` and `event`.

## Connection behavior

**Where to connect.** `ws://127.0.0.1:8765` when the game runs on the same
computer as the tracker. There is no path, login or subprotocol. The port is
`port` in `config.yaml`. Connect at any time. Messages sent before you connect
are not replayed: the first message you get is the current one.

**One message, one JSON object.** Every WebSocket message is a text message
holding exactly one JSON object. Objects are never combined or split.

**Everyone gets everything.** Any number of games or tools can be connected
at once, and each one receives every message.

**A frame for every camera image.** The tracker sends one `frame` for every
image it processes (about 15 to 30 per second), also when no hand is visible
(`"hands": []`). An empty list means "no hands right now". No frames at all
means the tracker has stopped or is stuck.

**Slow games skip frames, never events.** If your game reads messages more
slowly than they arrive, the tracker skips older frames for your game only.
Events are never skipped and arrive in order. Waiting events are sent before
the newest frame. If more than 100 events are waiting for one game, the
tracker closes that game's connection (close code 1008); connect again. A slow
game never slows down the tracker or other games.

**Read everything that is waiting.** In each game frame (each update), read
all messages that have arrived and use only the newest `frame`, but handle
every `event`. The network buffers between tracker and game can hold several
hundred frames; a game that reads one message per update will fall seconds
behind.

**IDs are never reused** within one run of the tracker: a hand that is lost and
comes back gets a new ID. A hand counts as lost when it has been missing from
the frames for more than 300 ms. A hand missing for a shorter time (for
example one or two frames where the camera did not see it) may come back with
the same ID; it is simply not in the frames meanwhile. When the tracker is
restarted, IDs start again at 1 and `timestamp_ms` starts again at 0. So when
you reconnect, forget all hands you knew.

**When the tracker stops** it closes every connection with close code 1001
("going away"). If the connection drops, try again every second or so.

**From another computer.** Set `host: 0.0.0.0` in `config.yaml` on the tracker
computer and restart the tracker. The game then connects to
`ws://<tracker computer's IP address>:8765`. Windows Firewall must allow the
port (Windows usually asks the first time the tracker starts). Both
computers must be on the same network.

**Testing without the tracker's camera.** `python scripts\fake_tracker.py`
sends moving fake hands and select events with exactly this behavior, and
`python fake_game.py` shows and checks what a game receives (see README.md).

## Coordinates

- `x`, `y` are the position of the **index fingertip** (MediaPipe landmark 8).
- Range is 0 to 1. `(0, 0)` is the **top left** of the camera image,
  `(1, 1)` the bottom right.
- The image is **not mirrored**. If the game needs a mirrored view, it flips
  `x` itself (`1 - x`).
- Values outside 0 to 1 are never sent.

## Fields in every message

| Field | Type | Meaning |
|---|---|---|
| `type` | string | `"frame"` or `"event"` |
| `version` | integer | Format version. `1` in v1.0.0 |
| `timestamp_ms` | integer | Milliseconds since the tracking service started |

## `frame` message

Sent for every processed camera image.

| Field | Type | Meaning |
|---|---|---|
| `hands` | list of hand objects | All hands visible in this image. `[]` when no hand is visible |

Each hand object:

| Field | Type | Meaning |
|---|---|---|
| `id` | integer | Hand ID. Stays the same while the hand is tracked. Never reused within one run: a hand missing for more than 300 ms that comes back gets a new ID |
| `x` | number, 0 to 1 | Index fingertip, horizontal |
| `y` | number, 0 to 1 | Index fingertip, vertical |
| `confidence` | number, 0 to 1 | MediaPipe handedness score. A rough quality signal only, not a probability that the position is correct |

Example ([`contracts/frame.sample.json`](../contracts/frame.sample.json)):

```json
{
  "type": "frame",
  "version": 1,
  "timestamp_ms": 152340,
  "hands": [
    { "id": 1, "x": 0.42, "y": 0.63, "confidence": 0.94 },
    { "id": 3, "x": 0.77, "y": 0.18, "confidence": 0.88 }
  ]
}
```

No hand visible ([`contracts/frame_empty.sample.json`](../contracts/frame_empty.sample.json)):

```json
{
  "type": "frame",
  "version": 1,
  "timestamp_ms": 152373,
  "hands": []
}
```

## `event` message

Sent once, at the moment an action happens. It is not repeated in later frames.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Which action: `"hold_start"`, `"select"` or `"hold_cancel"`; reserved, not sent by v1.0.0: `"grab"`, `"release"` (see below) |
| `hand_id` | integer | `id` of the hand that did it, as in `frame` messages |
| `x` | number, 0 to 1 | Where it happened (see below which point) |
| `y` | number, 0 to 1 | Where it happened |

### Hold-to-select: the three event names

A camera above the table cannot tell a touch from a hover, so a player
selects by holding the fingertip still on one spot. Each hand has its own
hold, so two hands can select at the same time.

A hold starts at an **anchor point**: where the fingertip stopped moving
(more exactly, where it entered a new spot). It lasts while the fingertip
stays within `hold_radius` (default 0.03, in 0-1 coordinates) of the anchor.
The times below count from the moment the anchor was set (defaults in
brackets, set in `config.yaml`).

| `name` | Sent when | `x`, `y` |
|---|---|---|
| `hold_start` | The fingertip has stayed on the spot for `hold_start_ms` (200 ms). Once per hold | The anchor point |
| `select` | The fingertip has stayed on the spot for `hold_seconds` (1 s). Once per hold | The average fingertip position during the hold (steadier than any single point) |
| `hold_cancel` | A hold that sent `hold_start` breaks before its `select`: the fingertip leaves the spot, or the hand is gone longer than `hold_grace_ms` (300 ms) | The anchor point |

Rules a game can rely on:

- Every hold that sends `hold_start` ends with exactly one `select` or one
  `hold_cancel` for the same `hand_id`. The only exception: the tracker stops
  or the connection drops first.
- A short hold (less than `hold_start_ms`) sends nothing at all.
- There is no `hold_cancel` after a `select`. After a `select` the finger has
  to leave the spot before the next hold can start; holding on gives no second
  `select`.
- A hand that is missing for up to `hold_grace_ms` keeps its hold.
- `hold_start` and `select` arrive in this order. When frames are slow they
  can arrive with the same `timestamp_ms`.

**What a game can do with them:** start a progress ring at `x`, `y` on
`hold_start`, fill it over the remaining time (`hold_seconds` minus
`hold_start_ms`, 0.8 s by default), act on `select`, and remove the ring on
`select` or `hold_cancel`.

**Doing it yourself:** if the game wants its own selection rules, set
`actions_enabled: false` in `config.yaml`. The tracker then sends no events,
and the game can work from the fingertip positions in the `frame` messages.

Adding event names does not change `version`: games ignore names they do not
know (see "Notes for the game side").

Examples, one hold of hand 1 whose anchor was set at 152400 ms
([`event_hold_start.sample.json`](../contracts/event_hold_start.sample.json),
[`event.sample.json`](../contracts/event.sample.json)):

```json
{
  "type": "event",
  "version": 1,
  "timestamp_ms": 152600,
  "name": "hold_start",
  "hand_id": 1,
  "x": 0.42,
  "y": 0.63
}
```

```json
{
  "type": "event",
  "version": 1,
  "timestamp_ms": 153400,
  "name": "select",
  "hand_id": 1,
  "x": 0.42,
  "y": 0.63
}
```

A hold of hand 3 that broke off
([`event_hold_cancel.sample.json`](../contracts/event_hold_cancel.sample.json)):

```json
{
  "type": "event",
  "version": 1,
  "timestamp_ms": 154950,
  "name": "hold_cancel",
  "hand_id": 3,
  "x": 0.77,
  "y": 0.18
}
```

### Drag and drop: `grab` and `release` (reserved)

**Not sent by the tracker in v1.0.0**: it has no pinch detection. The names
are part of the format so that games and the browser adapter (`adapter/`) can
be built and tested against them (`adapter/dev_server.py` sends them in its
demo scene), and a future pinch detector can add them without changing
`version`.

| `name` | Sent when | `x`, `y` |
|---|---|---|
| `grab` | The hand starts holding something (for example a pinch closes). Once per grab | Where the grab happened |
| `release` | The hand lets go (the pinch opens) | Where it let go |

Rules a game can rely on:

- `grab` and `release` alternate for each `hand_id`: never two `grab`s
  without a `release` in between.
- Between them, the hand's position in the `frame` messages is where the
  held thing is.
- If the hand is lost while grabbing, there may be no `release`: treat a hand
  that disappeared from the frames as released (cancelled).

Examples ([`event_grab.sample.json`](../contracts/event_grab.sample.json),
[`event_release.sample.json`](../contracts/event_release.sample.json)):

```json
{
  "type": "event",
  "version": 1,
  "timestamp_ms": 155200,
  "name": "grab",
  "hand_id": 2,
  "x": 0.3,
  "y": 0.55
}
```

```json
{
  "type": "event",
  "version": 1,
  "timestamp_ms": 156800,
  "name": "release",
  "hand_id": 2,
  "x": 0.62,
  "y": 0.48
}
```

## Notes for the game side

- Read `type` first, then handle the message. Ignore message types and
  event names you do not know, so later additions do not break the game.
- If `version` is not `1`, the format has changed in a way that may break
  your code.
- Do not rely on the order of keys in a JSON object.

## Questions for the game team

1. Can your engine receive WebSocket messages?
2. Is one fingertip per hand enough, or do you need all 21 points?
3. Do you need events other than `"hold_start"`, `"select"`, `"hold_cancel"`
   and the reserved `"grab"` and `"release"`?
4. Will the game run on the same computer as the tracker?
