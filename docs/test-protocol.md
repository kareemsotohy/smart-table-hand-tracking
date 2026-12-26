# Test protocol: top-view recordings

> **Only team members' hands are recorded. No recordings of children, ever.**
> Real tests with children are done by the game team, with the parents'
> consent, and are out of scope here. Recordings and reports stay in the
> git-ignored `recordings/` folder and are never committed or uploaded.

This protocol says how to record test videos on the real table camera (or the
best camera available), how to label them, and how to turn them into a report
that says whether the hand tracking meets its targets.

```
1. set up the camera          (checklist below)
2. record S1-S9               python scripts/record_video.py --name s1_one_hand_sides
3. write a labels file each   recordings/<name>.labels.yaml (recordings/README.md)
4. run the evaluation         python scripts/evaluate.py
5. read the report            recordings/reports/<timestamp>/report.md
6. measure the delay once     python scripts/delay_counter.py (manual, below)
```

## Targets

| Target | How it is measured |
|---|---|
| At least 20 FPS processed | `evaluate.py`: frames per second through the whole pipeline |
| Under 150 ms from camera to published message | `evaluate.py` measures processing only (read the frame -> published). The full delay is measured by hand once: [Measuring the end-to-end delay](#measuring-the-end-to-end-delay) |
| Hand detected in at least 95 % of frames where a hand is expected | detection rate over labelled segments with hands |
| No ID changes while a hand stays in view | new IDs inside a segment beyond `expected_hands` |
| Select events matched | expected selects with a produced select within ±500 ms; missed and extra are listed |

## Camera setup checklist

- [ ] **Height and angle**: camera straight above the middle of the table,
      looking down (not tilted), high enough that the whole table is in the
      image with a little margin. Write the height in the labels `notes`.
- [ ] **Fixed**: camera and table don't move between recordings. If one moves,
      pick the table area again (`scripts/roi_picker.py`).
- [ ] **Resolution and FPS**: as in `config.yaml` (`width`, `height`, `fps`;
      default 1280x720 at 30). Record at the resolution you plan to use live.
- [ ] **Exposure**: turn off auto-exposure and auto white balance if the camera
      allows it (camera app, or the camera's web page for a network camera). A
      fixed exposure keeps the frame rate constant and stops the image from
      pumping when hands come in. Use a short exposure (no motion blur).
- [ ] **Table area**: set `roi` in `config.yaml` with
      `python scripts/roi_picker.py` (docs/camera-setup.md).
- [ ] **Constant frame rate**: the evaluation uses video time. Record with
      `scripts/record_video.py`, which writes exactly the config's fps and
      prints the frame rate the camera really delivered. If you use the camera's
      own app or a phone, choose a fixed frame rate (no "variable frame rate"
      or "auto" mode, no slow motion) and convert later if needed, e.g.
      `ffmpeg -i in.mp4 -r 30 -vsync cfr out.mp4`.
- [ ] **Lighting**: normal room light, no direct sun on the table unless that
      is the test (S7).

### Recording with record_video.py

```
python scripts/record_video.py --name s1_one_hand_sides       # camera from config.yaml
python scripts/record_video.py --source 1 --name s3_eight_hands
python scripts/record_video.py --source rtsp://user:pass@192.168.1.50:554/stream1 --name s6
```

`S` starts a recording, `S` again stops and saves it as
`recordings/<name>_<date>-<time>.mp4`; `Q` quits. When a recording stops, it
prints the camera's real frame rate. If it says the camera is slower than the
config's fps, frames were repeated to keep the time right; fix the camera
(lower resolution, more light, auto-exposure off) and record again.

Name the files after the scenario (`s1_...`, `s2_...`), and rename each
recording's labels file to match the video
(`s1_one_hand_sides_20261223-101500.labels.yaml`).

## Before you record

- [ ] Everyone in the video is a team member and agrees to be recorded. No children.
- [ ] No faces or screens with private information in the image (only the table).
- [ ] Camera checklist above done; `roi` set.
- [ ] Note the conditions for the labels `notes`: who, which hands, light,
      camera height, sleeves.
- [ ] Have a stopwatch or the recording timer visible to you, so you can follow
      the timings below.
- [ ] Start every video with 2 s of empty table, and end with 2 s of empty table.
- [ ] Do a 10 s test recording and play it back once before recording everything.

## Scenarios

Each scenario lists the movements, the duration and a label template. Times in
the templates are examples: replace them with the times in your video. Move at
two speeds where it says so: **slow** (about 10 cm/s, like reaching for
something carefully) and **normal** (like playing a game).

Segments marked `still: true` measure fingertip jitter: keep the index finger
pointing at one spot and don't move it.

### S1: one hand, from each of the 4 sides

**Answers:** risks (a) small hands, (b) rotated hands from 4 sides.
**Duration:** about 60 s.

1. 2 s empty table.
2. From the **bottom** edge: the hand comes in slowly, the index finger points,
   moves slowly to the middle, stops for 2 s (still), moves at normal speed to
   2-3 places, leaves the table. Empty for 1 s.
3. The same from the **right**, **top** and **left** edges (walk around the
   table, or ask another team member for the other sides).
4. 2 s empty table.

```yaml
scenario: S1
notes: "who, hand, light, camera height"
segments:
  - {start_s: 0.0, end_s: 2.0, expected_hands: 0}
  - {start_s: 2.0, end_s: 6.0, expected_hands: 1, side: bottom, note: "slow in, to middle"}
  - {start_s: 6.0, end_s: 8.0, expected_hands: 1, side: bottom, still: true}
  - {start_s: 8.0, end_s: 13.0, expected_hands: 1, side: bottom, note: "normal speed"}
  - {start_s: 14.0, end_s: 15.0, expected_hands: 0}
  # ... the same three segments for right, top, left
# no 'events:' here: events are checked in S4
```

The `still` part is 2 s, longer than `hold_seconds` (1.0 s), so a select will
happen there. That's why S1 leaves `events` out: without an `events:` list,
selects are not checked (with `events: []` they would all count as extra).

### S2: two hands of one person

**Answers:** basic multi-hand detection and ID stability.
**Duration:** about 40 s.

1. 2 s empty.
2. Right hand comes in from the bottom, moves for 5 s.
3. Left hand comes in too; both move independently for 10 s, about 30 cm apart.
4. Both hands still for 2 s (still).
5. Hands come close to each other (5 cm apart) and move back apart, 3 times.
6. Left hand leaves, then the right. 2 s empty.

```yaml
scenario: S2
segments:
  - {start_s: 0.0, end_s: 2.0, expected_hands: 0}
  - {start_s: 2.0, end_s: 7.0, expected_hands: 1, side: bottom, note: "right hand"}
  - {start_s: 7.5, end_s: 17.5, expected_hands: 2, note: "both moving"}
  - {start_s: 17.5, end_s: 19.5, expected_hands: 2, still: true}
  - {start_s: 19.5, end_s: 30.0, expected_hands: 2, note: "close together 3 times"}
  - {start_s: 31.0, end_s: 34.0, expected_hands: 1}
  - {start_s: 35.0, end_s: 37.0, expected_hands: 0}
```

### S3: four people, eight hands

**Answers:** risk (c) 8 hands at once and FPS; (b) hands from all sides.
**Duration:** about 60 s. Run `evaluate.py` with `--max-hands 8` (or set
`max_hands: 8`), and once more with `--realtime` to see how many frames a live
camera would skip.

1. 2 s empty. One person on each side of the table.
2. One by one, every 2 s, each person puts one hand in (4 hands).
3. One by one, each puts the second hand in (8 hands). All move like playing
   for 15 s.
4. All 8 hands still for 2 s.
5. Hands leave and come back: each person takes one hand out for 2 s and puts
   it back, one after the other (so 7 hands most of the time).
6. Everyone leaves together. 2 s empty.

```yaml
scenario: S3
segments:
  - {start_s: 0.0, end_s: 2.0, expected_hands: 0}
  - {start_s: 2.5, end_s: 4.0, expected_hands: 1, side: bottom}
  - {start_s: 4.5, end_s: 6.0, expected_hands: 2}
  - {start_s: 6.5, end_s: 8.0, expected_hands: 3}
  - {start_s: 8.5, end_s: 10.0, expected_hands: 4}
  # ... 5, 6, 7
  - {start_s: 16.5, end_s: 31.5, expected_hands: 8, note: "all playing"}
  - {start_s: 31.5, end_s: 33.5, expected_hands: 8, still: true}
  - {start_s: 34.0, end_s: 35.5, expected_hands: 7, note: "bottom person, one hand out"}
  # ...
  - {start_s: 52.0, end_s: 54.0, expected_hands: 0}
```

ID changes are counted per segment, so when a hand leaves and comes back, put
the return in a new segment (a new ID there is expected and is not counted).

### S4: hold still on 9 targets (hold-to-select)

**Answers:** select events; fingertip jitter.
**Duration:** about 35 s.

Put 9 small paper markers on the table in a 3x3 grid (corners, edge middles,
centre), or show the 9 targets of a game on the projector.

1. 2 s empty.
2. One hand comes in from the bottom.
3. For each target, in order: move the index fingertip to it, hold it still for
   1.5 s, move to the next one (about 1 s).
4. Leave. 2 s empty.
5. Optional: repeat with the other hand, and with a hand from another side.

A select should happen `hold_seconds` (1.0 s in config.yaml) after the finger
stops. Label the expected select time, not the time the finger stopped.

```yaml
scenario: S4
segments:
  - {start_s: 0.0, end_s: 2.0, expected_hands: 0}
  - {start_s: 2.0, end_s: 3.0, expected_hands: 1, side: bottom}
  - {start_s: 3.0, end_s: 4.5, expected_hands: 1, still: true, note: "target 1"}
  - {start_s: 4.5, end_s: 5.5, expected_hands: 1}
  - {start_s: 5.5, end_s: 7.0, expected_hands: 1, still: true, note: "target 2"}
  # ... targets 3-9
events:
  - {time_s: 4.0, name: select}
  - {time_s: 6.5, name: select}
  # ... one per target
```

A full example: [recordings/labels.example.yaml](../recordings/labels.example.yaml).

### S5: pinch, drag 20 cm, release

**Skipped in this version.** There is no pinch detection in v1.0.0, so
`grab` and `release` are never produced and risk (d) can't be tested. If pinch
detection is added: pinch thumb and index over a marker,
drag it 20 cm in a straight line in 2 s, release; 5 times from different
sides. Label `grab` at the pinch and `release` at the opening.

### S6: hands crossing, leaving and re-entering (ID stability)

**Answers:** "no ID changes while a hand stays in view".
**Duration:** about 45 s. Two people, one hand each.

1. 2 s empty.
2. Both hands in, from the bottom and from the top. Move for 5 s.
3. The hands cross each other's paths 5 times (one passes over the middle while
   the other comes the other way), about 10 cm apart, at normal speed.
4. One hand passes right over the other, touching, 3 times.
5. One hand leaves for 2 s and comes back on the same side; then the other.
6. Both leave. 2 s empty.

```yaml
scenario: S6
segments:
  - {start_s: 0.0, end_s: 2.0, expected_hands: 0}
  - {start_s: 2.5, end_s: 20.0, expected_hands: 2, note: "crossing 5 times"}
  - {start_s: 20.0, end_s: 28.0, expected_hands: 2, note: "passing over, touching"}
  - {start_s: 28.5, end_s: 30.0, expected_hands: 1, note: "top hand out"}
  - {start_s: 31.0, end_s: 34.0, expected_hands: 2, note: "top hand back"}
  # ...
```

Keep the crossing part as one long segment: any new ID inside it is an ID change.

### S7: lighting

**Answers:** risk (e) lighting changes.
**Duration:** 4 x 20 s, one video, or one video per light.

One hand from the bottom: 5 s moving, 2 s still, a few holds; the same
movements in each light:

1. normal room light;
2. dim (main light off, curtains closed);
3. a strong desk lamp shining on the table from the side;
4. the projector showing a colourful game on the table (in a dark room).

Put the light in each segment's `note` (the report groups segments by the
words normal, dim, lamp, projector, light). Change the light while the table is
empty, and leave 2 s after each change for the camera to adjust.

```yaml
scenario: S7
segments:
  - {start_s: 2.0, end_s: 7.0, expected_hands: 1, side: bottom, note: "normal light"}
  - {start_s: 7.0, end_s: 9.0, expected_hands: 1, still: true, note: "normal light"}
  - {start_s: 12.0, end_s: 17.0, expected_hands: 1, side: bottom, note: "dim light"}
  - {start_s: 17.0, end_s: 19.0, expected_hands: 1, still: true, note: "dim light"}
  # ... lamp, projector
```

### S8: sleeves, bracelets, skin tones

**Answers:** whether detection depends on how hands look.
**Duration:** 20 s per variation.

The same movements as S7 (normal light), with: long sleeves down to the wrist;
a watch or bracelets; gloves are out of scope. If team members with different
skin tones agree to take part, record one 20 s part each. Put the variation in
`note`.

### S9: two minutes of continuous play

**Answers:** stability and memory over time; FPS under real play.
**Duration:** 2 minutes, 2-4 people.

Play one of the games on the projector, or move like playing: hands in and out,
holds, crossing. Label it coarsely: only the parts where you are sure of the
hand count, and leave the rest as gaps. The report shows the memory before and
after each video; it should not keep growing.

## Summary

| Scenario | Duration | People / hands | Answers |
|---|---|---|---|
| S1 one hand, 4 sides | 60 s | 1 / 1 | (a) small hands, (b) rotation from 4 sides |
| S2 two hands | 40 s | 1 / 2 | multi-hand detection, IDs |
| S3 eight hands | 60 s | 4 / 8 | (c) 8 hands and FPS, (b) |
| S4 9 targets, hold | 35 s | 1 / 1 | select events, jitter |
| S5 pinch drag | - | - | (d) pinch: **skipped, no pinch detection in v1.0.0** |
| S6 crossing, re-entering | 45 s | 2 / 2 | ID stability |
| S7 lighting | 4 x 20 s | 1 / 1 | (e) lighting |
| S8 sleeves, skin tones | 20 s each | 1+ / 1 | (a), robustness |
| S9 continuous play | 2 min | 2-4 / up to 8 | stability, memory, FPS |

## Running the evaluation

```
python scripts/evaluate.py                         # all videos in recordings/
python scripts/evaluate.py --videos recordings/s3_eight_hands_20261223-101500.mp4 --max-hands 8
python scripts/evaluate.py --realtime              # at the videos' own speed, like a live camera
python scripts/evaluate.py --roi 0.15,0.1,0.7,0.8  # try another table area without editing config.yaml
```

Options: `--videos` (folder or file, default `recordings/`), `--config`,
`--out` (report folder), `--max-hands`, `--roi`, `--realtime`, `--margin`
(seconds left out at each end of a segment, default 0.25).

The default mode processes every frame as fast as it can: its FPS shows how
fast this computer is. `--realtime` feeds frames at the video's own speed and
skips the frames the computer is too slow for, like a live camera: use it to
check hold-to-select and ID numbers under live conditions. Timestamps are
video time in both modes.

A video without a labels file (or with a broken one) still gets FPS, timing and
hands-over-time numbers and is marked unlabelled. A video that can't be opened
is listed with its error; the others still run.

## Reading the report

`recordings/reports/<timestamp>/report.md` (and the same numbers in
`metrics.json`):

- **Targets**: PASS / FAIL / NO DATA per target. "Under 150 ms" is always
  PARTLY: the report only knows the processing time; add the manual
  measurement below.
- **Risks (a)-(e)**: the numbers that answer each risk, or what to record if
  there is no data.
- **Videos**: one row per video, then a section per video:
  - FPS and the time per stage (capture = reading and decoding the frame,
    detect, track, smooth, map, actions, publish), mean and 95th percentile.
    Detect is nearly all of it.
  - Hands per second: the most hands seen in each second, one digit per second.
  - A table per labelled segment: frames counted, **exact** (frames with exactly
    the expected number of hands), **missed** (fewer), **extra** (more), IDs
    seen, **ID changes** (new IDs beyond `expected_hands`) and, for `still`
    segments, **jitter**: the standard deviation of the fingertip x and y in
    0-1 units and as a percentage of the hand size (the diagonal of the hand's
    box in pixels). "published" is after smoothing (what the game gets), "raw"
    is before.
  - Events: each expected event matched (with its time offset), missed, or
    extra.
- **What to change next**: suggestions computed from the numbers.

Detection rate in the targets table counts frames in segments with at least one
expected hand. A rate below 100 % in a segment with 0 expected hands means
false hands (extra).

## Measuring the end-to-end delay

`evaluate.py` measures processing only. The camera's own delay (exposure,
encoding, USB or network) and the time until the game draws it come on top.
Measure them once per camera like this:

1. Run `python scripts/delay_counter.py`: a window with a big millisecond
   counter. Put it on the screen (or a second screen) where the table camera
   can see it, e.g. tilt a laptop screen under the camera, or hold a tablet
   showing it under the camera. Press `f` for full screen if the camera sees it
   too small.
2. Run `python main.py` with its preview. Place the preview window next to the
   counter window on the same screen, so one phone video sees both: the real
   counter, and the counter as the camera saw it inside the preview.
3. Film the screen with a phone in slow motion (240 FPS if it can) for about
   10 s.
4. Step through the phone video. In 10 frames spread over the video, write down
   both numbers: real counter minus the counter in the preview = delay.
5. Report the median and the largest of the 10.

This measures camera -> detection -> published -> drawn on screen. The preview
is drawn right after the message is published, so the result is the
camera-to-message delay plus one screen refresh (about 17 ms at 60 Hz). The
target is under 150 ms. A screenshot (Win+Shift+S) of both windows works the
same way when a phone isn't available, and is a good first check.

If the delay is too high: check `processing` in the report first (FPS too low
means frames queue up), then the camera (a network camera often adds
100-300 ms: lower its resolution or bitrate, or use its sub-stream), then the
screen (game mode on the projector).

## What to do if results are bad

| Symptom in the report | What to try |
|---|---|
| Low detection rate everywhere, small hand size (under about 80 px) | Set the table area with `scripts/roi_picker.py` so MediaPipe sees bigger hands; raise the camera resolution; lower the camera |
| Low detection from one side only (risk b) | Move the camera to the centre of the table; check that side isn't darker; record that side again to confirm |
| Missed hands with 6-8 hands (risk c) | Set `max_hands: 8`; use the roi; check that hands don't overlap a lot in the image |
| Under 20 FPS | Set the roi; lower `max_hands` to what the game needs; lower the camera resolution; close other programs; check `detect` ms |
| Extra hands (false hands) | Cover or crop out printed hands, posters, mirrors or the projector image of hands; set the roi |
| ID changes | Look at the video where they happen: usually the hand was missed for more than 300 ms. Fix detection first (light, roi, resolution) |
| Jitter more than 2 % of the hand size | Lower `smoothing_min_cutoff` (`scripts/tune_smoothing.py`); more light; turn off auto-exposure |
| Missed selects | Raise `hold_radius` a little; check detection during the hold |
| Extra selects | Raise `hold_seconds`; lower `hold_radius` |
| Worse in dim light or with the projector (risk e) | More even light on the table; turn off auto-exposure and set a fixed exposure; lower projector brightness; try a camera with better low-light performance |
| Camera FPS below the config's (record_video.py says so) | More light; auto-exposure off; lower the resolution; another USB port (USB 3) |

After a change, run `evaluate.py` again on the same videos and compare the two
reports.
