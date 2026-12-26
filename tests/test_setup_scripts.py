"""scripts/check_setup.py and scripts/download_model.py, with mocks: no camera,
no network, no real installation changes."""

import hashlib
import importlib.metadata
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from capture import CaptureError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_setup as cs  # noqa: E402
import download_model as dm  # noqa: E402

MODEL = ROOT / "models" / "hand_landmarker.task"


# --- download_model.py -------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_opener(data, calls=None):
    def opener(url, timeout):
        if calls is not None:
            calls.append((url, timeout))
        return FakeResponse(data)
    return opener


def failing_opener(url, timeout):
    raise OSError("network unreachable")


def setup_files(tmp_path, data=b"model bytes"):
    checksum = tmp_path / "m.task.sha256"
    checksum.write_text(f"{hashlib.sha256(data).hexdigest()}  m.task\n", encoding="utf-8")
    return tmp_path / "models" / "m.task", checksum


def run_dm(args, opener):
    out = io.StringIO()
    code = dm.main([str(a) for a in args], opener=opener, out=out)
    return code, out.getvalue()


def test_checksum_file_in_the_repo_matches_the_committed_model():
    assert dm.expected_sha256() == dm.sha256_of(MODEL)
    assert dm.URL.startswith("https://storage.googleapis.com/mediapipe-models/hand_landmarker/")


def test_download_when_missing_and_verify(tmp_path):
    model, checksum = setup_files(tmp_path)
    calls = []
    code, log = run_dm(["--model", model, "--checksum-file", checksum, "--url", "https://x/m"],
                       fake_opener(b"model bytes", calls))
    assert code == 0, log
    assert model.read_bytes() == b"model bytes"
    assert calls == [("https://x/m", dm.TIMEOUT_S)]
    assert "Model missing" in log and "checksum verified" in log
    assert list(model.parent.glob("*.part")) == []


def test_existing_good_model_is_not_downloaded_again(tmp_path):
    model, checksum = setup_files(tmp_path)
    model.parent.mkdir()
    model.write_bytes(b"model bytes")
    calls = []
    code, log = run_dm(["--model", model, "--checksum-file", checksum], fake_opener(b"x", calls))
    assert code == 0 and calls == [] and "Model OK" in log


def test_wrong_download_is_rejected_and_nothing_saved(tmp_path):
    model, checksum = setup_files(tmp_path)
    code, log = run_dm(["--model", model, "--checksum-file", checksum],
                       fake_opener(b"tampered bytes"))
    assert code == 1 and "checksum mismatch" in log
    assert not model.exists()
    assert list(model.parent.glob("*")) == []


def test_damaged_model_is_replaced(tmp_path):
    model, checksum = setup_files(tmp_path)
    model.parent.mkdir()
    model.write_bytes(b"half a fil")
    code, log = run_dm(["--model", model, "--checksum-file", checksum],
                       fake_opener(b"model bytes"))
    assert code == 0 and "damaged" in log and model.read_bytes() == b"model bytes"


def test_failed_download_keeps_the_old_file(tmp_path):
    model, checksum = setup_files(tmp_path)
    model.parent.mkdir()
    model.write_bytes(b"old")
    code, log = run_dm(["--model", model, "--checksum-file", checksum, "--force"],
                       failing_opener)
    assert code == 1 and "network unreachable" in log
    assert model.read_bytes() == b"old"
    assert list(model.parent.glob("*.part")) == []


def test_check_only_never_downloads(tmp_path):
    model, checksum = setup_files(tmp_path)
    calls = []
    code, log = run_dm(["--model", model, "--checksum-file", checksum, "--check"],
                       fake_opener(b"model bytes", calls))
    assert code == 1 and calls == [] and "Run: python scripts/download_model.py" in log


def test_bad_checksum_file(tmp_path):
    bad = tmp_path / "bad.sha256"
    bad.write_text("not-a-checksum\n", encoding="utf-8")
    code, log = run_dm(["--checksum-file", bad, "--model", tmp_path / "m"], failing_opener)
    assert code == 1 and "Cannot read the checksum" in log


# --- check_setup.py: single checks ---------------------------------------------------

def test_python_version():
    assert cs.check_python((3, 13, 5)).status == "OK"
    r = cs.check_python((3, 12, 1))
    assert r.status == "FAIL" and "3.12.1" in r.message and "py -3.13 -m venv" in r.fix


def test_venv(tmp_path):
    (tmp_path / ".venv").mkdir()
    venv = str(tmp_path / ".venv")
    assert cs.check_venv(venv, "C:/Python313", tmp_path).status == "OK"
    r = cs.check_venv("C:/Python313", "C:/Python313", tmp_path)
    assert r.status == "FAIL" and "not running inside .venv" in r.message
    r = cs.check_venv("C:/Python313", "C:/Python313", tmp_path / "nothing")
    assert r.status == "FAIL" and "no .venv folder" in r.message
    assert cs.check_venv("C:/other/venv", "C:/Python313", tmp_path).status == "WARN"


def test_packages():
    pins = {"mediapipe": "1.4.0", "websockets": "17.4"}

    def version(name):
        if name == "mediapipe":
            raise importlib.metadata.PackageNotFoundError(name)
        return "17.4"
    r = cs.check_packages(pins, version)
    assert r.status == "FAIL" and "mediapipe" in r.message and "pip install" in r.fix
    r = cs.check_packages(pins, lambda name: "0.1")
    assert r.status == "WARN" and "mediapipe 0.1 (needs 1.4.0)" in r.message
    assert cs.check_packages(pins, lambda n: pins[n]).status == "OK"


def test_read_pins_from_the_real_requirements():
    pins = cs.read_pins()
    assert {"mediapipe", "opencv-contrib-python", "websockets", "PyYAML", "pytest"} <= set(pins)
    assert "-c" not in pins


def write_config(tmp_path, **extra):
    values = {"source": 0, "max_hands": 2, "width": 640, "height": 480, "fps": 30,
              "hold_seconds": 1.0, "hold_radius": 0.03, "port": 8765,
              "model_path": MODEL.as_posix(), **extra}
    path = tmp_path / "config.yaml"
    path.write_text("".join(f"{k}: {v}\n" for k, v in values.items()), encoding="utf-8")
    return path


def test_config(tmp_path):
    result, config = cs.check_config(write_config(tmp_path))
    assert result.status == "OK" and config.max_hands == 2
    result, config = cs.check_config(write_config(tmp_path, max_hands=12))
    assert result.status == "FAIL" and config is None and "max_hands" in result.message
    assert "config-reference.md" in result.fix
    result, _ = cs.check_config(tmp_path / "missing.yaml")
    assert result.status == "FAIL" and "file not found" in result.message


def test_model(tmp_path):
    assert cs.check_model(MODEL).status == "OK"
    r = cs.check_model(tmp_path / "none.task")
    assert r.status == "FAIL" and "download_model.py" in r.fix
    other = tmp_path / "other.task"
    other.write_bytes(b"x")
    assert cs.check_model(other).status == "WARN"


def test_damaged_model_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "ROOT", tmp_path)
    (tmp_path / "models").mkdir()
    model = tmp_path / "models" / "hand_landmarker.task"
    model.write_bytes(b"broken")
    r = cs.check_model(model, ROOT / "models" / "hand_landmarker.task.sha256")
    assert r.status == "FAIL" and "damaged" in r.message and "--force" in r.fix


class FakeSource:
    def __init__(self, image=np.zeros((480, 640, 3), np.uint8), error=None, connected=True):
        self.image, self.error, self.connected = image, error, connected
        self.closed = False

    def open(self):
        if self.error:
            raise self.error
        return self

    def read(self):
        return SimpleNamespace(image=self.image)

    def close(self):
        self.closed = True


def config_with(source):
    return SimpleNamespace(source=source)


def test_source_camera_ok_and_closed():
    fake = FakeSource()
    r = cs.check_source(config_with(0), lambda c: fake)
    assert r.status == "OK" and "Camera 0: 640x480" in r.message and fake.closed


def test_source_camera_not_found():
    fake = FakeSource(error=CaptureError("Camera 0 could not be opened."))
    r = cs.check_source(config_with(0), lambda c: fake)
    assert r.status == "FAIL" and "could not be opened" in r.message
    assert "Teams" in r.fix and fake.closed


def test_source_camera_sends_no_image():
    r = cs.check_source(config_with(1), lambda c: FakeSource(image=None))
    assert r.status == "FAIL" and "sent no image" in r.message


def test_source_video_file(tmp_path):
    r = cs.check_source(config_with(str(tmp_path / "missing.mp4")), lambda c: FakeSource())
    assert r.status == "FAIL" and "video file not found" in r.message
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x")
    assert cs.check_source(config_with(str(video)), lambda c: FakeSource()).status == "OK"


def test_source_stream_hides_the_password():
    url = "rtsp://admin:secret@192.168.1.50:554/stream1"
    r = cs.check_source(config_with(url), lambda c: FakeSource(connected=False))
    assert r.status == "FAIL" and "did not send an image" in r.message
    assert "secret" not in r.message and "admin:***@" in r.message
    assert cs.check_source(config_with(url), lambda c: FakeSource()).status == "OK"


def test_source_unexpected_error_is_reported():
    r = cs.check_source(config_with(0), lambda c: FakeSource(error=RuntimeError("cv2 broke")))
    assert r.status == "FAIL" and "cv2 broke" in r.message


def test_port():
    assert cs.check_port("WebSocket port", "127.0.0.1", 8765, lambda h, p: True).status == "OK"
    r = cs.check_port("WebSocket port", "127.0.0.1", 8765, lambda h, p: False)
    assert r.status == "FAIL" and "in use" in r.message


def test_port_free_really_binds():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        taken = s.getsockname()[1]
        assert not cs.port_free("127.0.0.1", taken)


def test_games_folder(tmp_path):
    assert cs.check_games(tmp_path / "nope").status == "FAIL"
    assert cs.check_games(tmp_path).status == "FAIL"
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "other.html").write_text("<html></html>", encoding="utf-8")
    assert cs.check_games(tmp_path).status == "FAIL"      # subfolders are not served
    (tmp_path / "game.html").write_text("<html></html>", encoding="utf-8")
    r = cs.check_games(tmp_path)
    assert r.status == "OK" and "1 HTML page" in r.message


# --- check_setup.py: the whole run ------------------------------------------------

def good_deps(**over):
    deps = {"version_info": (3, 13, 2), "prefix": str(ROOT / ".venv"), "base_prefix": "C:/Py",
            "pins": {"websockets": "17.4"}, "version": lambda n: "17.4",
            "make_source": lambda c: FakeSource(), "is_free": lambda h, p: True}
    deps.update(over)
    return deps


def run_cs(args, deps):
    out = io.StringIO()
    code = cs.main([str(a) for a in args], out=out, deps=deps)
    return code, out.getvalue()


def test_everything_ok(tmp_path):
    games = tmp_path / "games"
    games.mkdir()
    (games / "a.html").write_text("x", encoding="utf-8")
    code, log = run_cs(["--config", write_config(tmp_path), "--games", games], good_deps())
    assert code == 0, log
    assert log.count("[OK  ]") == 9 and "All checks passed." in log


def test_failures_give_exit_code_1_and_a_fix(tmp_path):
    code, log = run_cs(["--config", write_config(tmp_path)],
                       good_deps(version_info=(3, 11, 0), is_free=lambda h, p: False))
    assert code == 1
    assert "[FAIL] Python" in log and "[FAIL] WebSocket port" in log
    assert "-> " in log and "2 check(s) failed" in log


def test_missing_packages_skip_the_rest(tmp_path):
    def version(name):
        raise importlib.metadata.PackageNotFoundError(name)
    code, log = run_cs(["--config", write_config(tmp_path)], good_deps(version=version))
    assert code == 1 and "skipped: packages missing" in log and "Source" not in log


def test_bad_config_stops_before_the_camera(tmp_path):
    opened = []
    code, log = run_cs(["--config", write_config(tmp_path, port=0)],
                       good_deps(make_source=lambda c: opened.append(c) or FakeSource()))
    assert code == 1 and "[FAIL] Config" in log and opened == []


def test_no_source_option(tmp_path):
    opened = []
    code, log = run_cs(["--config", write_config(tmp_path), "--no-source"],
                       good_deps(make_source=lambda c: opened.append(c)))
    assert code == 0 and opened == [] and "[WARN] Source: not checked" in log
