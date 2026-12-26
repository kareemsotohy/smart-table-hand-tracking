"""Record test videos from the table camera into recordings/.

    python scripts/record_video.py --name s1_one_hand_sides
    python scripts/record_video.py --source 1 --name s3_eight_hands
    python scripts/record_video.py --source rtsp://user:pass@192.168.1.50:554/stream1

The camera (or network stream) and its resolution and frame rate come from
config.yaml; --source overrides the source. A preview window opens:

    S       start recording / stop and save
    Q, Esc  quit (a recording in progress is saved first)

Each recording is saved as recordings/<name>_<date>-<time>.mp4. Then write its
labels file next to it (recordings/README.md).

Constant frame rate: the file is written at exactly the config's fps. If the
camera delivers fewer frames, the last frame is repeated; if it delivers more,
extra frames are dropped. So one second of video is always one second of real
time, which the evaluation needs. The camera's actual frame rate is printed
when a recording stops: if it is well below the config's fps, lower the
resolution or the fps in config.yaml, or add light (many webcams slow down in
dim light).

Only team members' hands. No recordings of children, ever
(docs/test-protocol.md). Videos are git-ignored: never commit them.
"""

import argparse
import datetime
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from capture import CaptureError, VideoSource  # noqa: E402
from config import ConfigError, load_config, redact_source, source_kind  # noqa: E402
from debug_view import draw_roi, put_text  # noqa: E402

WINDOW = "Record (S start/stop, Q quit)"
FOURCC = "mp4v"


def output_path(folder, name, now=None):
    now = now or datetime.datetime.now()
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name) or "recording"
    return Path(folder) / f"{safe}_{now:%Y%m%d-%H%M%S}.mp4"


class Recorder:
    """Writes frames at a constant fps, repeating or dropping camera frames so
    that video time follows the clock. make_writer(path, fourcc, fps, size):
    cv2.VideoWriter, replaceable for tests."""

    def __init__(self, fps, make_writer=cv2.VideoWriter):
        self.fps = float(fps)
        self._make_writer = make_writer
        self.writer = None
        self.path = None

    @property
    def recording(self):
        return self.writer is not None

    def start(self, path, size, now):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        writer = self._make_writer(str(path), cv2.VideoWriter_fourcc(*FOURCC), self.fps, size)
        if not writer.isOpened():
            raise OSError(f"cannot write {path} ({FOURCC}, {size[0]}x{size[1]})")
        self.writer, self.path, self.size = writer, path, size
        self.started, self.last = now, now
        self.camera_frames = self.written = self.repeated = self.dropped = 0
        self._previous = None

    def add(self, image, now):
        """One camera frame at clock time `now` (seconds)."""
        if not self.recording:
            return
        self.camera_frames += 1
        self.last = now
        # frames the file should hold by now: one per 1/fps since the start
        due = int((now - self.started) * self.fps + 1e-6) + 1   # 1e-6: float rounding
        if due <= self.written:
            self.dropped += 1
            return
        if self._previous is not None:
            while self.written < due - 1:      # the camera was late: repeat the last frame
                self.writer.write(self._previous)
                self.written += 1
                self.repeated += 1
        self.writer.write(image)
        self.written += 1
        self._previous = image

    def stop(self):
        """Close the file. Returns a summary dict, or None if not recording."""
        if not self.recording:
            return None
        self.writer.release()
        self.writer = None
        elapsed = self.last - self.started
        return {"path": self.path, "seconds": self.written / self.fps,
                "written": self.written, "camera_frames": self.camera_frames,
                "camera_fps": (self.camera_frames - 1) / elapsed if elapsed > 0 else None,
                "repeated": self.repeated, "dropped": self.dropped, "fps": self.fps}


def describe(summary):
    fps = summary["camera_fps"]
    text = (f"Saved {summary['path']}: {summary['seconds']:.1f} s, {summary['written']} frames "
            f"at {summary['fps']:g} FPS. Camera delivered "
            + (f"{fps:.1f} FPS" if fps else "too few frames to measure")
            + f" ({summary['repeated']} frames repeated, {summary['dropped']} dropped).")
    if fps and fps < summary["fps"] * 0.9:
        text += ("\n  The camera is slower than the config's fps: lower the resolution or fps, "
                 "add light, or turn off auto-exposure (docs/test-protocol.md).")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record test videos into recordings/")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--source", default=None,
                        help="webcam index or rtsp/http URL (default: source in the config)")
    parser.add_argument("--name", default="recording", help="file name start, e.g. s1_one_hand")
    parser.add_argument("--out", type=Path, default=ROOT / "recordings")
    args = parser.parse_args(argv)

    if "OPENCV_LOG_LEVEL" not in os.environ:
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"Config error in {e}", file=sys.stderr)
        return 2
    source = config.source
    if args.source is not None:
        source = int(args.source) if args.source.isdigit() else args.source
    if source_kind(source) == "file":
        print(f"The source is a video file ({source}); record from a camera: "
              "--source 0, or a camera URL.", file=sys.stderr)
        return 2

    video = VideoSource(source, width=config.width, height=config.height, fps=config.fps,
                        reconnect_initial_ms=config.reconnect_initial_ms,
                        reconnect_max_ms=config.reconnect_max_ms)
    recorder = Recorder(config.fps)
    shown = False
    try:
        video.open()
        print(f"Opened {video.description} ({redact_source(source)})")
        print("Only team members' hands. No children. S: start/stop, Q: quit.")
        while True:
            frame = video.read()
            now = time.monotonic()
            if frame.image is None:            # network camera down
                key = cv2.waitKey(100) & 0xFF
            else:
                size = (frame.image.shape[1], frame.image.shape[0])
                if recorder.recording and size != recorder.size:
                    print(describe(recorder.stop()))
                    print("The image size changed; recording stopped.")
                recorder.add(frame.image, now)
                view = frame.image.copy()
                draw_roi(view, config.roi)
                if recorder.recording:
                    secs = now - recorder.started
                    cv2.circle(view, (24, 24), 10, (0, 0, 255), -1)
                    put_text(view, f"REC {secs:5.1f} s  {recorder.path.name}", (42, 32),
                             (0, 0, 255))
                else:
                    put_text(view, f"{size[0]}x{size[1]}  S: record  Q: quit", (10, 32))
                cv2.imshow(WINDOW, view)
                key = cv2.waitKey(1) & 0xFF
            if key in (ord("s"), ord("S")):
                if recorder.recording:
                    print(describe(recorder.stop()))
                elif frame.image is not None:
                    path = output_path(args.out, args.name)
                    recorder.start(path, size, now)
                    recorder.add(frame.image, now)
                    print(f"Recording {path} ...")
            elif key in (ord("q"), ord("Q"), 27):
                break
            elif shown and cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break                           # window closed
            shown = shown or frame.image is not None
    except CaptureError as e:
        print(f"Capture error: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"Cannot record: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        if recorder.recording:
            print(describe(recorder.stop()))
        video.close()
        cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    sys.exit(main())
