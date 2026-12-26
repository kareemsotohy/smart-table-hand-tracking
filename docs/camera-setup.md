# Camera setup: network camera, table area, up to 8 hands

The real camera will look down at the table, probably over the network, with
up to 4 children (8 hands). This page covers connecting such a camera,
choosing the table area (`roi`), measuring speed, and what is still untested.

## Using a network camera

Put the camera's stream URL in `config.yaml` as `source`:

```yaml
source: rtsp://user:password@192.168.1.20:554/stream1
max_hands: 8
reconnect_initial_ms: 500
reconnect_max_ms: 5000
```

- Accepted: `rtsp://`, `rtsps://`, `http://` and `https://` (for example an
  MJPEG stream such as `http://192.168.1.21:8080/video`). The exact path
  depends on the camera model; it is in its manual or web page, often
  `/stream1`, `/h264`, `/live` or `/Streaming/Channels/101`.
- The password is shown as `***` in everything the program prints. It is
  still written in `config.yaml` in plain text: don't commit a config with a
  real password.
- `width`, `height` and `fps` don't apply: set the resolution and frame rate
  in the camera's own settings. 1280x720 at 15-30 FPS is a good start;
  higher resolution helps small hands but costs network and decoding time.

**What the program does:**
- It opens the stream with OpenCV's FFMPEG backend, over TCP, with
  low-latency options (`OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp|fflags;nobuffer|flags;low_delay`).
  If you set `OPENCV_FFMPEG_CAPTURE_OPTIONS` yourself, yours is used and a
  line says so.
- A background thread reads all the time and keeps only the newest frame, so
  a slow computer skips frames instead of falling further and further behind.
- If the stream drops (network, camera restart), it reconnects on its own.
  It waits `reconnect_initial_ms` (500 ms), then twice as long each time, up
  to `reconnect_max_ms` (5 s). It never gives up.
- Meanwhile games get an empty `frame` message about every 100 ms (no hands,
  so holds are cancelled), and the preview shows **DISCONNECTED**. The state
  change is printed once ("disconnected", "reconnected"), not every frame.
- If the camera is not reachable at start, the program starts anyway, sends
  empty frames and keeps trying.
- Opening or reading gives up after 3 s, so Ctrl+C stops the program within
  a few seconds even when the network hangs.

### Testing without a network camera

**A phone as an IP camera (free).** Install an IP-camera app (for example
"IP Webcam" on Android, or any app that offers an RTSP or MJPEG URL). Put
the phone and the laptop on the same Wi-Fi, start the server in the app, and
use the URL it shows, for example `http://192.168.1.50:8080/video` or
`rtsp://192.168.1.50:8080/h264_ulaw.sdp`. Hold the phone above a table,
pointing down. Don't record children.

**A recorded video as an RTSP stream on this computer.** Use
[MediaMTX](https://github.com/bluenviron/mediamtx) (one free program, no
installation) and [FFmpeg](https://ffmpeg.org/):

```
mediamtx.exe                                    (first window; listens on port 8554)
ffmpeg -re -stream_loop -1 -i recordings\top_view.mp4 -c copy -f rtsp rtsp://localhost:8554/table
```

Then `source: rtsp://localhost:8554/table`. If the video is not H.264, use
`-c:v libx264 -preset veryfast -tune zerolatency` instead of `-c copy`. Stop
FFmpeg to see the DISCONNECTED banner and the reconnects; start it again and
the hands come back.

### Typical latency problems

| Symptom | Likely cause | What to do |
|---|---|---|
| Delay of 1-3 s that does not shrink | The camera's own buffer or a long GOP (keyframe interval) | In the camera settings: lowest latency mode, keyframe every 1 s or less, no "smart codec" |
| Delay grows over minutes | Frames queue up somewhere | We already keep only the newest frame; check the camera's frame rate isn't higher than needed |
| Grey or smeared frames, artefacts | UDP packet loss | We use TCP by default; if you changed it to UDP, go back to TCP |
| Frequent reconnects | Weak Wi-Fi | Use a cable for the camera, or lower the bitrate |
| High CPU | Decoding a big stream | Lower the camera resolution (e.g. 1280x720), or use the camera's second (sub) stream |
| Long start | Camera waits for a keyframe | Shorter keyframe interval |

The statistics line (`stats_interval_seconds`) shows the delay from receiving
a frame to publishing it; the network and camera delay come on top. To see
the whole delay, film a stopwatch on a phone with the camera and compare it
with the preview.

## Setting the table ROI

The detector looks for palms in a downscaled copy of the image. In a wide
view, a child's hand may be only a few dozen pixels after that, and is
missed. Giving the detector only the table rectangle makes hands bigger.

```
python scripts\roi_picker.py
```

It shows a frame from the `source` in `config.yaml` (or `--source 1`, a
video file with `--at 5` for the frame 5 s in, or a URL). Drag a rectangle
around the table and press Enter. It prints the line for `config.yaml`:

```yaml
roi: {x: 0.105, y: 0.062, w: 0.79, h: 0.875}
```

- Values are fractions of the full camera image, from the top left. The
  default `{x: 0, y: 0, w: 1, h: 1}` is the whole image and costs nothing
  extra.
- Draw it a little larger than the play area: a hand whose index fingertip is
  outside the rectangle is not reported at all.
- It is a straight rectangle, not a perspective correction. A camera looking
  at the table at an angle is corrected by the browser adapter's calibration
  (`adapter/README.md`), which is not affected by the roi.
- The output does not change: positions are still in full-frame camera
  coordinates (0-1, not mirrored), so the message format, smoothing, actions
  and the adapter's calibration work as before. You do not need to
  recalibrate after changing the roi.
- The rectangle must be at least 100x100 pixels at the camera's resolution;
  a smaller one gives a warning. The preview draws it in orange.

## Measuring speed with more hands

```
python scripts\benchmark_hands.py
python scripts\benchmark_hands.py --source recordings\top_view.mp4 --seconds 20
python scripts\benchmark_hands.py --mosaic 2x2
```

Runs the real detector and the rest of the pipeline (no WebSocket) for 10 s
per setting: `max_hands` 2, 4 and 8, on the full frame and on the roi (from
the config, `--roi x,y,w,h`, or an example). It prints FPS and milliseconds
per stage.

- MediaPipe's cost grows with the hands it actually sees, not with
  `max_hands`. With no hands in view every setting costs about the same.
  Measure with hands in view or with a recording that has several hands.
- With a camera, FPS cannot exceed the camera's frame rate; compare
  "detect" instead.
- `--mosaic 2x2` tiles each frame 4 times at a quarter size, to get more and
  smaller hands into one image. **This is a rough stress test only**: tiled
  copies of the same hands are not 4 children at a real table, and a good
  result is not proof that the real table works.

## Up to 8 hands

`max_hands` may be 1 to 8 (4 children x 2 hands); outside that range the
program does not start. The tracker matches hands to IDs with the Hungarian
algorithm: 8 hands plus recently lost ones take under 1 ms per frame. The
earlier search tried every pairing, which took about 0.5 s per frame with
8 hands and 8 recently lost ones. IDs stay unique and are never reused. The
preview has 8 hand colours.

## Still untested

The test protocol for answering these with recorded videos is in
[test-protocol.md](test-protocol.md) (scenarios S1-S9, `scripts/evaluate.py`).

- **The real camera:** model, mounting height, lens, resolution, frame rate,
  network, and its actual delay. Everything above was tested with a laptop
  webcam and with fake streams in the unit tests.
- **Hands from 4 sides:** children around the table reach in rotated (fingers
  pointing up, down, left and right in the image). MediaPipe is trained
  mostly on upright hands; detection of hands pointing "down" from the far
  side has not been measured.
- **Small hands in a wide view:** how many pixels a child's hand needs, with
  and without the roi, at the real camera's resolution.
- **8 real hands at once:** speed and ID stability were checked with
  synthetic hands (tests) and the tiled stress test only.
- **Projector light** on hands, and hands close together or overlapping.
