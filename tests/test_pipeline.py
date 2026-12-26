"""Whole-pipeline tests without a camera.

A fake source and a fake detector play a scripted scene; tracker, smoothing,
mapping, actions and the publisher are the real ones, and a real WebSocket
client on localhost receives what a game would.
"""

import json
import random
import socket
import threading
import time

import numpy as np
import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

import main as main_module
from actions import ActionDetector
from capture import Frame
from config import check_timing, load_config
from detector import Hand
from fake_game import MessageValidator
from pipeline import STAGES, Pipeline, Stats, StepResult, TimingCheck
from publisher import Publisher
from smoothing import HandSmoother
from tracker import HandTracker

STEP = 33                       # ms between frames
IMAGE = np.zeros((90, 160, 3), dtype=np.uint8)


# --- fakes ------------------------------------------------------------------

def hand_at(x, y):
    """A hand whose palm and index fingertip are both at (x, y)."""
    return Hand(np.tile([x, y, 0.0], (21, 1)).astype(np.float32), "Right", 0.9)


class Scene:
    """frames: one list of (x, y) per frame, one point per visible hand.
    interrupt_at: frame number at which read() raises KeyboardInterrupt (Ctrl+C).
    gate: a threading.Event the first read() waits for (until a game is connected).
    pace: called with the frame number before each read; the tests use it to wait
          until the game has the previous frame. The publisher sends a slow game
          only the newest frame, and the tests run much faster than a camera.
    """

    def __init__(self, frames, interrupt_at=None, gate=None, step=STEP, pace=None):
        self.frames = frames
        self.interrupt_at = interrupt_at
        self.gate = gate
        self.pace = pace
        self.step = step
        self.position = 0
        self.opened = self.closed = False
        self.description = "fake source"
        self.detector_closed = False

    # source
    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def read(self):
        if self.gate is not None and self.position == 0:
            assert self.gate.wait(10), "test never opened the gate"
        if self.pace is not None:
            self.pace(self.position)
        if self.position == self.interrupt_at:
            raise KeyboardInterrupt
        if self.position >= len(self.frames):
            return None
        n = self.position
        self.position += 1
        return Frame(IMAGE, n * self.step, n)

    # detector
    def detect(self, image, timestamp_ms):
        return [hand_at(x, y) for x, y in self.frames[timestamp_ms // self.step]]


class FakeDetector:
    def __init__(self, scene):
        self.scene = scene
        self.closed = False

    def detect(self, image, timestamp_ms):
        return self.scene.detect(image, timestamp_ms)

    def close(self):
        self.closed = True


def still(x, y, n, jitter=0.002, seed=0):
    rng = random.Random(seed)
    return [[(x + rng.uniform(-jitter, jitter), y + rng.uniform(-jitter, jitter))]
            for _ in range(n)]


def moving(n, speed=0.4):
    """A hand sliding to the right at `speed` image widths per second (60 frames: to 0.89)."""
    return [[(0.1 + speed * i * STEP / 1000, 0.5)] for i in range(n)]


# --- a real game client --------------------------------------------------------

class Game:
    """Connects to the publisher and collects every message until the connection closes."""

    def __init__(self, port):
        self.ws = connect(f"ws://127.0.0.1:{port}", proxy=None, open_timeout=5,
                          close_timeout=1, legacy=True)
        self.texts = []
        self.close_code = None
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while True:
                self.texts.append(self.ws.recv(timeout=10))
        except ConnectionClosed as e:
            self.close_code = e.rcvd.code if e.rcvd else None
        except TimeoutError:
            pass

    def wait_closed(self):
        self.thread.join(10)
        assert not self.thread.is_alive(), "connection was not closed"

    @property
    def messages(self):
        return [json.loads(t) for t in self.texts]

    @property
    def frames(self):
        return [m for m in self.messages if m["type"] == "frame"]

    @property
    def events(self):
        return [(m["name"], m["hand_id"]) for m in self.messages if m["type"] == "event"]

    def problems(self):
        v = MessageValidator()
        return [(t, p) for t in self.texts for p in v.check(t)[1]]


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError("timed out")


def play(frames, game=True, **actions_kwargs):
    """Runs a scene through a Pipeline with a real publisher and (optionally) a game.
    Returns (game or None, list of StepResult)."""
    scene = Scene(frames)
    publisher = Publisher("127.0.0.1", 0, log=lambda m: None).start()
    client = None
    try:
        if game:
            client = Game(publisher.port)
            wait_for(lambda: publisher.client_count == 1)
            scene.pace = lambda n: wait_for(lambda: len(client.frames) >= n)
        pipeline = Pipeline(scene, scene, HandTracker(), HandSmoother(),
                            ActionDetector(**actions_kwargs), publisher)
        results = []
        while (r := pipeline.step()) is not None:
            results.append(r)
        pipeline.finish()
        if client:  # every frame and the final empty one have arrived
            wait_for(lambda: len(client.frames) == len(frames) + 1)
    finally:
        publisher.stop()
    if client:
        client.wait_closed()
    return client, results


def pipeline_threads():
    return [t.name for t in threading.enumerate()
            if t.name in ("publisher", "camera") and t.is_alive()]


# --- the pipeline -----------------------------------------------------------------

def test_messages_arrive_in_the_agreed_format():
    game, results = play(still(0.4, 0.6, 45))
    assert game.problems() == []
    for m in game.messages:
        assert m["version"] == 1
        if m["type"] == "frame":
            assert set(m) == {"type", "version", "timestamp_ms", "hands"}
            for h in m["hands"]:
                assert set(h) == {"id", "x", "y", "confidence"}
        else:
            assert set(m) == {"type", "version", "timestamp_ms", "name", "hand_id", "x", "y"}


def test_the_game_gets_the_smoothed_and_mapped_positions():
    game, results = play(still(0.4, 0.6, 10))
    sent = [[(h["id"], h["x"], h["y"]) for h in f["hands"]] for f in game.frames[:-1]]
    assert sent == [[(h.id, h.x, h.y) for h in r.hands] for r in results]
    raw = [r.tracked[0].hand.index_tip[0] for r in results]
    smooth = [r.hands[0].x for r in results]
    assert np.std(smooth[3:]) < np.std(raw[3:])          # smoothing is in the pipeline


def test_a_frame_for_every_processed_image_and_timestamps_increase():
    game, results = play(still(0.4, 0.6, 20) + [[]] * 10)
    stamps = [m["timestamp_ms"] for m in game.messages]
    frame_stamps = [f["timestamp_ms"] for f in game.frames]
    assert frame_stamps == [i * STEP for i in range(30)] + [29 * STEP + 1]
    assert stamps == sorted(stamps)
    assert all(b > a for a, b in zip(frame_stamps, frame_stamps[1:]))


def test_empty_frames_when_no_hand_is_visible():
    game, _ = play([[]] * 10)
    assert len(game.frames) == 11 and all(f["hands"] == [] for f in game.frames)
    assert game.events == []


def test_a_still_hand_gives_hold_start_then_one_select():
    game, _ = play(still(0.4, 0.6, 75))                 # 2.5 s
    assert game.events == [("hold_start", 1), ("select", 1)]
    select = next(m for m in game.messages if m.get("name") == "select")
    assert select["timestamp_ms"] >= 1000
    assert select["x"] == pytest.approx(0.4, abs=0.01) and select["y"] == pytest.approx(0.6, abs=0.01)


def test_events_use_the_positions_the_game_saw():
    game, results = play(still(0.4, 0.6, 40))
    start = next(m for m in game.messages if m.get("name") == "hold_start")
    first = game.frames[0]["hands"][0]           # the hold starts where the hand appeared
    assert (start["x"], start["y"]) == (first["x"], first["y"])


def test_a_moving_hand_gives_no_events():
    game, _ = play(moving(60))
    assert game.events == []
    assert game.problems() == []


def test_hand_ids_are_never_reused():
    # hand appears, gone 0.5 s, back at the same place; then gone 0.1 s (keeps its id)
    frames = still(0.5, 0.5, 10) + [[]] * 15 + still(0.5, 0.5, 10) + [[]] * 3 + still(0.5, 0.5, 10)
    game, _ = play(frames)
    ids = [h["id"] for f in game.frames for h in f["hands"]]
    assert ids == [1] * 10 + [2] * 20
    assert game.problems() == []


def test_two_hands_select_independently():
    left, right = still(0.2, 0.3, 75, seed=1), still(0.8, 0.7, 75, seed=2)
    game, _ = play([a + b for a, b in zip(left, right)])
    assert all(len(f["hands"]) == 2 for f in game.frames[:-1])
    assert sorted(game.events) == [("hold_start", 1), ("hold_start", 2), ("select", 1), ("select", 2)]
    assert game.problems() == []


def test_no_game_connected_is_harmless():
    _, results = play(still(0.4, 0.6, 45), game=False)
    assert len(results) == 45
    assert [e.name for r in results for e in r.events] == ["hold_start", "select"]


def test_without_publisher_the_pipeline_still_runs():
    scene = Scene(still(0.4, 0.6, 45))
    pipeline = Pipeline(scene, scene, HandTracker(), HandSmoother(), ActionDetector(), None)
    results = []
    while (r := pipeline.step()) is not None:
        results.append(r)
    pipeline.finish()
    assert pipeline.frames == 45 and pipeline.client_count == 0
    assert [e.name for r in results for e in r.events] == ["hold_start", "select"]


def test_step_reports_every_stage_delay_and_skipped_frames():
    class Skipping(Scene):
        def read(self):
            f = super().read()
            return None if f is None else Frame(f.image, f.timestamp_ms, f.index * 2)

    scene = Skipping(still(0.4, 0.6, 3))
    pipeline = Pipeline(scene, scene, HandTracker(), HandSmoother(), ActionDetector(), None)
    first, second = pipeline.step(), pipeline.step()
    assert set(first.stage_ms) == set(STAGES)
    assert all(v >= 0 for v in first.stage_ms.values())
    assert first.delay_ms == pytest.approx(sum(first.stage_ms.values()))
    assert (first.skipped, second.skipped) == (0, 1)


# --- stats and the timing check ----------------------------------------------------

def result_with(ms, hands=1, skipped=0):
    return StepResult(None, [], [], [None] * hands, [], {s: ms for s in STAGES},
                      ms * len(STAGES), skipped)


def test_stats_summary_every_interval():
    now = [0.0]
    stats = Stats(5, clock=lambda: now[0])
    texts = []
    for i in range(151):                    # 30 FPS for 5 s
        now[0] = i / 30
        texts.append(stats.add(result_with(1.0 if i % 20 else 10.0, skipped=i % 50 == 0),
                               clients=2))
    shown = [t for t in texts if t]
    assert len(shown) == 1
    text = shown[0]
    assert "FPS" in text and "30." in text
    for stage in STAGES:
        assert stage in text
    assert "camera's own delay is not included" in text
    assert "frames skipped: 4" in text and "clients: 2" in text
    detect = next(line for line in text.splitlines() if "detect" in line).split()
    assert float(detect[1]) == pytest.approx((143 + 8 * 10) / 151, abs=0.05) and float(detect[2]) == 10.0


def test_stats_interval_zero_is_off():
    stats = Stats(0, clock=lambda: 1000.0)
    assert all(stats.add(result_with(1.0)) is None for _ in range(100))


def test_timing_check_runs_once_after_30_frames():
    calls = []
    check = TimingCheck(lambda interval: calls.append(interval) or ["slow"], after_frames=30)
    out = [check.add(i * 50) for i in range(100)]
    assert [o for o in out if o is not None] == [["slow"]]
    assert out.index(["slow"]) == 30 and calls == [50.0]


def test_check_timing_warns_when_times_are_shorter_than_a_frame(tmp_path):
    cfg = load_config(write_config(tmp_path, hold_grace_ms=50, smoothing_reset_ms=60))
    assert check_timing(cfg, 33) == []
    warnings = check_timing(cfg, 67)            # 15 FPS
    assert len(warnings) == 2
    assert "hold_grace_ms (50 ms)" in warnings[0] and "67 ms at 14.9 FPS" in warnings[0]
    assert "smoothing_reset_ms (60 ms)" in warnings[1]
    assert any("new id" in w for w in check_timing(cfg, 400))


# --- main.py ----------------------------------------------------------------------

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_config(tmp_path, **extra):
    lines = {"source": 0, "max_hands": 4, "width": 1280, "height": 720, "fps": 30,
             "hold_seconds": 1.0, "hold_radius": 0.03, "port": free_port(),
             "model_path": "models/hand_landmarker.task", "preview": "false",
             "stats_interval_seconds": 0, **extra}
    path = tmp_path / "config.yaml"
    path.write_text("".join(f"{k}: {v}\n" for k, v in lines.items()), encoding="utf-8")
    return path


class MainRun:
    """Runs main.main() in a thread with a scripted scene, a game connected first."""

    def __init__(self, tmp_path, frames, *args, interrupt_at=None, game=True, **config):
        self.path = write_config(tmp_path, **config)
        self.port = load_config(self.path).port
        self.gate = threading.Event()
        self.scene = Scene(frames, interrupt_at=interrupt_at, gate=self.gate)
        self.detector = FakeDetector(self.scene)
        self.configs = []
        self.out, self.err = [], []
        self.code = None
        thread = threading.Thread(target=self._main, args=(args,), daemon=True)
        thread.start()
        self.game = None
        if game:
            self.game = self._connect()
            self.scene.pace = lambda n: wait_for(lambda: len(self.game.frames) >= n)
        self.gate.set()
        thread.join(20)
        assert not thread.is_alive(), "main() did not return"
        if self.game:
            self.game.wait_closed()

    def _main(self, args):
        class Out:
            def __init__(self, lines):
                self.lines = lines

            def write(self, text):
                self.lines.append(text)

            def flush(self):
                pass

        def make_detector(config):
            self.configs.append(config)
            return self.detector

        self.code = main_module.main(["--config", str(self.path), *args],
                                     make_source=lambda config: self.scene,
                                     make_detector=make_detector,
                                     out=Out(self.out), err=Out(self.err))

    def _connect(self):
        end = time.monotonic() + 10
        while True:
            try:
                return Game(self.port)
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.05)

    @property
    def text(self):
        return "".join(self.out)


def test_main_video_end_sends_a_last_empty_frame_and_exits_cleanly(tmp_path):
    run = MainRun(tmp_path, still(0.4, 0.6, 45))
    assert run.code == 0
    frames = run.game.frames
    assert len(frames) == 46
    assert frames[-1]["hands"] == [] and frames[-1]["timestamp_ms"] == 44 * STEP + 1
    assert run.game.events == [("hold_start", 1), ("select", 1)]
    assert run.game.close_code == 1001              # server going away
    assert run.game.problems() == []
    assert "Stopped: end of video." in run.text and "event" in run.text
    assert run.scene.closed and run.detector.closed
    assert pipeline_threads() == []


def test_main_ctrl_c_shuts_down_cleanly(tmp_path):
    run = MainRun(tmp_path, still(0.4, 0.6, 45), interrupt_at=20)
    assert run.code == 130
    assert len(run.game.frames) == 20 and run.game.close_code == 1001
    assert "Ctrl+C" in run.text
    assert run.scene.closed and run.detector.closed
    assert pipeline_threads() == []


def test_main_no_publish_runs_without_a_server(tmp_path):
    run = MainRun(tmp_path, still(0.4, 0.6, 45), "--no-publish", game=False)
    assert run.code == 0
    assert "Not publishing" in run.text and "event" in run.text     # events still detected
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", run.port), timeout=1).close()
    assert pipeline_threads() == []


def test_main_prints_stats_and_timing_warnings(tmp_path):
    run = MainRun(tmp_path, still(0.4, 0.6, 45), "--stats-interval", "0.000001",
                  game=False, hold_grace_ms=10)
    assert run.code == 0
    assert "ms per stage" in run.text and "frames skipped" in run.text
    warnings = [line for line in "".join(run.err).splitlines() if line.startswith("Warning")]
    assert len(warnings) == 1 and "hold_grace_ms (10 ms)" in warnings[0]


def test_main_passes_max_hands_8_to_the_detector(tmp_path):
    run = MainRun(tmp_path, [[]] * 3, game=False, max_hands=8)
    assert run.code == 0 and run.configs[0].max_hands == 8


def test_real_detector_accepts_8_hands():
    from detector import HandDetector
    from main import DEFAULT_CONFIG
    model = load_config(DEFAULT_CONFIG).model_path
    with HandDetector(model, 8) as detector:
        assert detector.max_hands == 8
        assert detector.detect(np.zeros((240, 320, 3), np.uint8), 0) == []


@pytest.mark.parametrize("args", [["--stats-interval", "-1"], ["--stats-interval", "x"]])
def test_main_rejects_bad_stats_interval(args):
    with pytest.raises(SystemExit):
        main_module.parse_args(args)


def test_desk_profile_uses_camera_override_and_short_hold(tmp_path):
    run = MainRun(tmp_path, [[]] * 3, "--desk", "--camera", "1", game=False)
    assert run.code == 0
    config = run.configs[0]
    assert (config.source, config.max_hands) == (1, 2)
    assert config.actions_enabled and config.hold_seconds == 0.7 and config.hold_start_ms == 200
