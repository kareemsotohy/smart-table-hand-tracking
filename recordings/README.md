# recordings/

Test videos for `scripts/evaluate.py`, and the labels that say what should
happen in each one.

**Only team members' hands are recorded. No recordings of children, ever.**
Tests with children are run by the game team, with the parents' consent, and
are not part of this folder.

Git ignores everything in this folder except this file and
`labels.example.yaml`. Never commit videos, images, labels or reports that
belong to real recordings. They stay on the computer that recorded them, or
in the team's shared drive.

```
recordings/
  s1_one_hand_sides.mp4           the video (record it with scripts/record_video.py)
  s1_one_hand_sides.labels.yaml   what happens in it (you write this)
  reports/20261223-101500/        made by scripts/evaluate.py
    report.md
    metrics.json
```

How to record each scenario: [docs/test-protocol.md](../docs/test-protocol.md).

## The labels file

A labels file sits next to its video and has the same name, ending in
`.labels.yaml` instead of `.mp4`. You don't label every frame. You write:

- **segments**: stretches of time with the number of hands that should be
  visible, and
- **events**: the moments a select (or grab/release) should happen.

Play the video in any player that shows the time (VLC: the time in the
bottom left; press `E` to step one frame). Write down the times to about a
quarter of a second.

```yaml
scenario: S4                 # optional: S1-S9 from docs/test-protocol.md
notes: "Zyad, right hand, normal room light"   # optional, free text

segments:
  - start_s: 0.0             # seconds from the start of the video
    end_s: 2.0
    expected_hands: 0        # 0-8 hands that should be reported here
  - start_s: 2.0
    end_s: 4.5
    expected_hands: 1
    side: bottom             # optional: top, right, bottom or left (where the hand comes from)
    still: true              # optional: the fingertip does not move here (measures jitter)
    note: "first target"     # optional, free text

events:                      # optional; leave it out if you did not label events
  - time_s: 4.0              # when the event should happen
    name: select             # select, grab or release
    hand: "right"            # optional, free text
```

Rules the evaluator checks (a broken file is reported, and the video is then
evaluated as unlabelled):

- `start_s` < `end_s`, both 0 or more. Segments must not overlap. Gaps
  between segments are allowed: frames in a gap are not counted (use gaps for
  moments you are not sure about).
- `expected_hands` is a whole number from 0 to 8.
- `side` is one of `top`, `right`, `bottom`, `left`. The side is where the
  hand enters the table, as seen in the camera image (top = top of the image).
- Event `name` is `select`, `grab` or `release`. There is no pinch detection
  in v1.0.0, so grab and release are never produced and count as missed.
- Put text containing `:` or `,` in quotes.
- `events: []` means "no events should happen here", so every event produced
  counts as extra. If `events` is left out, events are not checked.

The evaluator leaves out 0.25 s at each end of a segment (`--margin`), so you
don't need to find the exact frame where a hand comes in.

A `select` should happen `hold_seconds` (config.yaml, 1.0 s by default)
after the finger stopped. Label the time you expect the select, not the time
the finger stopped. An event counts as matched if the same event is produced
within ±0.5 s.

A full example: [labels.example.yaml](labels.example.yaml).
