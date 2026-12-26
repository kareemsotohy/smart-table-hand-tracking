import subprocess
import sys
from pathlib import Path

import pytest

from config import Config, ConfigError, load_config

ROOT = Path(__file__).resolve().parent.parent

VALID = """\
source: 0
max_hands: 4
width: 1280
height: 720
fps: 30
hold_seconds: 1.0
hold_radius: 0.03
port: 8765
model_path: models/hand_landmarker.task
"""


def write(tmp_path, text, name="config.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def with_line_in(text, key, value):
    """text with the line for key replaced by 'key: value'."""
    return "\n".join(f"{key}: {value}" if line.startswith(f"{key}:") else line
                     for line in text.splitlines()) + "\n"


def with_line(key, value):
    return with_line_in(VALID, key, value)


def without_key(key):
    return "\n".join(l for l in VALID.splitlines() if not l.startswith(f"{key}:")) + "\n"


def error_for(tmp_path, text):
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, text))
    return str(info.value)


# --- valid ---------------------------------------------------------------

def test_valid_config(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert cfg == Config(
        source=0, max_hands=4, width=1280, height=720, fps=30,
        hold_seconds=1.0, hold_radius=0.03, port=8765,
        model_path=(tmp_path / "models" / "hand_landmarker.task").resolve(),
    )


def test_repo_config_is_valid_and_model_exists():
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.model_path == (ROOT / "models" / "hand_landmarker.task").resolve()
    assert cfg.model_path.is_file()


def test_source_can_be_a_video_path_relative_to_config(tmp_path):
    cfg = load_config(write(tmp_path, with_line("source", "videos/top_view.mp4")))
    assert cfg.source == str((tmp_path / "videos" / "top_view.mp4").resolve())


def test_optional_keys_get_defaults(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert cfg.video_mode == "realtime"
    assert cfg.reconnect_seconds == 3.0


def test_optional_keys_can_be_set(tmp_path):
    text = VALID + "video_mode: every_frame\nreconnect_seconds: 0\n"
    cfg = load_config(write(tmp_path, text))
    assert cfg.video_mode == "every_frame"
    assert cfg.reconnect_seconds == 0.0 and isinstance(cfg.reconnect_seconds, float)


def test_whole_numbers_allowed_for_float_fields(tmp_path):
    cfg = load_config(write(tmp_path, with_line("hold_seconds", "2")))
    assert cfg.hold_seconds == 2.0 and isinstance(cfg.hold_seconds, float)


# --- unknown and missing keys --------------------------------------------

def test_unknown_key(tmp_path):
    msg = error_for(tmp_path, VALID + "fsp: 30\n")
    assert "unknown key 'fsp'" in msg


@pytest.mark.parametrize("key", ["source", "port", "model_path"])
def test_missing_key(tmp_path, key):
    assert f"missing key '{key}'" in error_for(tmp_path, without_key(key))


def test_all_problems_reported_together(tmp_path):
    msg = error_for(tmp_path, without_key("port") + "colour: red\n")
    assert "missing key 'port'" in msg and "unknown key 'colour'" in msg


# --- wrong types ---------------------------------------------------------

@pytest.mark.parametrize("key, value", [
    ("source", "1.5"),
    ("source", "true"),
    ("max_hands", "'4'"),
    ("max_hands", "4.0"),
    ("width", "true"),
    ("fps", "null"),
    ("port", "'8765'"),
    ("hold_seconds", "one"),
    ("hold_radius", "false"),
    ("model_path", "5"),
])
def test_wrong_type(tmp_path, key, value):
    msg = error_for(tmp_path, with_line(key, value))
    assert f"'{key}' must be" in msg and "got" in msg


@pytest.mark.parametrize("line", [
    "video_mode: 1",
    "video_mode: slow",
    "reconnect_seconds: soon",
    "reconnect_seconds: true",
    "reconnect_seconds: -1",
])
def test_invalid_optional_keys(tmp_path, line):
    key = line.split(":")[0]
    assert f"'{key}' must be" in error_for(tmp_path, VALID + line + "\n")


# --- hold-to-select keys -----------------------------------------------------

def test_action_keys_defaults(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert (cfg.actions_enabled, cfg.hold_start_ms, cfg.hold_grace_ms) == (True, 200, 300)


def test_action_keys_can_be_set(tmp_path):
    text = VALID + "actions_enabled: false\nhold_start_ms: 0\nhold_grace_ms: 0\n"
    cfg = load_config(write(tmp_path, text))
    assert (cfg.actions_enabled, cfg.hold_start_ms, cfg.hold_grace_ms) == (False, 0, 0)


def test_repo_config_has_the_action_keys():
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.actions_enabled is True and cfg.hold_start_ms < cfg.hold_seconds * 1000


@pytest.mark.parametrize("line, expected", [
    ("actions_enabled: yes please", "'actions_enabled' must be true or false"),
    ("actions_enabled: 1", "'actions_enabled' must be true or false"),
    ("actions_enabled: 'true'", "'actions_enabled' must be true or false"),
    ("hold_grace_ms: 300.5", "'hold_grace_ms' must be a whole number of milliseconds"),
    ("hold_grace_ms: soon", "'hold_grace_ms' must be a whole number of milliseconds"),
    ("hold_grace_ms: true", "'hold_grace_ms' must be a whole number of milliseconds"),
    ("hold_grace_ms: -1", "'hold_grace_ms' must be 0 or more"),
    ("hold_start_ms: 0.2", "'hold_start_ms' must be a whole number of milliseconds"),
    ("hold_start_ms: null", "'hold_start_ms' must be a whole number of milliseconds"),
    ("hold_start_ms: -5", "'hold_start_ms' must be 0 or more"),
])
def test_invalid_action_keys(tmp_path, line, expected):
    assert expected in error_for(tmp_path, VALID + line + "\n")


@pytest.mark.parametrize("start_ms", [1000, 1500])
def test_hold_start_must_be_less_than_hold_seconds(tmp_path, start_ms):
    msg = error_for(tmp_path, VALID + f"hold_start_ms: {start_ms}\n")   # hold_seconds 1.0
    assert f"'hold_start_ms' ({start_ms} ms) must be less than hold_seconds (1.0 s" in msg


def test_default_hold_start_is_checked_against_a_short_hold_seconds(tmp_path):
    msg = error_for(tmp_path, with_line("hold_seconds", "0.2"))   # default hold_start 200 ms
    assert "'hold_start_ms' (200 ms) must be less than hold_seconds (0.2 s" in msg


def test_hold_start_just_below_hold_seconds_is_fine(tmp_path):
    assert load_config(write(tmp_path, VALID + "hold_start_ms: 999\n")).hold_start_ms == 999


# --- smoothing keys ------------------------------------------------------

def smoothing_values(cfg):
    return (cfg.smoothing_enabled, cfg.smoothing_min_cutoff, cfg.smoothing_beta,
            cfg.smoothing_d_cutoff, cfg.smoothing_reset_ms)


def test_smoothing_keys_defaults(tmp_path):
    assert smoothing_values(load_config(write(tmp_path, VALID))) == (True, 1.0, 10.0, 1.0, 300)


def test_smoothing_keys_can_be_set(tmp_path):
    text = VALID + ("smoothing_enabled: false\nsmoothing_min_cutoff: 0.5\nsmoothing_beta: 0\n"
                    "smoothing_d_cutoff: 2\nsmoothing_reset_ms: 0\n")
    cfg = load_config(write(tmp_path, text))
    assert smoothing_values(cfg) == (False, 0.5, 0.0, 2.0, 0)
    # whole numbers in the file become floats, like the other float keys
    assert all(type(v) is float for v in (cfg.smoothing_beta, cfg.smoothing_d_cutoff))


def test_repo_config_has_the_smoothing_keys():
    cfg = load_config(ROOT / "config.yaml")
    assert smoothing_values(cfg) == (True, 1.0, 10.0, 1.0, 300)


@pytest.mark.parametrize("line, expected", [
    ("smoothing_enabled: 1", "'smoothing_enabled' must be true or false"),
    ("smoothing_enabled: 'false'", "'smoothing_enabled' must be true or false"),
    ("smoothing_min_cutoff: 0", "'smoothing_min_cutoff' must be more than 0, got 0"),
    ("smoothing_min_cutoff: -1.5", "'smoothing_min_cutoff' must be more than 0"),
    ("smoothing_min_cutoff: .inf", "'smoothing_min_cutoff' must be more than 0, got inf"),
    ("smoothing_min_cutoff: .nan", "'smoothing_min_cutoff' must be more than 0, got nan"),
    ("smoothing_min_cutoff: fast", "'smoothing_min_cutoff' must be a number (Hz), got str"),
    ("smoothing_min_cutoff: true", "'smoothing_min_cutoff' must be a number (Hz), got bool"),
    ("smoothing_d_cutoff: 0", "'smoothing_d_cutoff' must be more than 0"),
    ("smoothing_d_cutoff: null", "'smoothing_d_cutoff' must be a number (Hz), got null"),
    ("smoothing_beta: -0.1", "'smoothing_beta' must be 0 or more, got -0.1"),
    ("smoothing_beta: .nan", "'smoothing_beta' must be 0 or more"),
    ("smoothing_beta: '10'", "'smoothing_beta' must be a number, got str"),
    ("smoothing_reset_ms: -1", "'smoothing_reset_ms' must be 0 or more"),
    ("smoothing_reset_ms: 300.0", "'smoothing_reset_ms' must be a whole number of milliseconds"),
    ("smoothing_reset_ms: false", "'smoothing_reset_ms' must be a whole number of milliseconds"),
])
def test_invalid_smoothing_keys(tmp_path, line, expected):
    assert expected in error_for(tmp_path, VALID + line + "\n")


def test_all_smoothing_problems_are_listed_at_once(tmp_path):
    msg = error_for(tmp_path, VALID + "smoothing_beta: -1\nsmoothing_reset_ms: x\n")
    assert "'smoothing_beta'" in msg and "'smoothing_reset_ms'" in msg


# --- preview, stats and max_hands ----------------------------------------

def test_preview_and_stats_defaults(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert (cfg.preview, cfg.stats_interval_seconds) == (True, 5.0)


def test_preview_and_stats_can_be_set(tmp_path):
    cfg = load_config(write(tmp_path, VALID + "preview: false\nstats_interval_seconds: 0\n"))
    assert (cfg.preview, cfg.stats_interval_seconds) == (False, 0.0)
    assert type(cfg.stats_interval_seconds) is float


def test_repo_config_has_preview_and_stats():
    cfg = load_config(ROOT / "config.yaml")
    assert (cfg.preview, cfg.stats_interval_seconds) == (True, 5.0)


@pytest.mark.parametrize("line, expected", [
    ("preview: 1", "'preview' must be true or false"),
    ("preview: 'no'", "'preview' must be true or false"),
    ("stats_interval_seconds: -1", "'stats_interval_seconds' must be 0 (off) or more"),
    ("stats_interval_seconds: .inf", "'stats_interval_seconds' must be 0 (off) or more"),
    ("stats_interval_seconds: often", "'stats_interval_seconds' must be a number of seconds"),
    ("stats_interval_seconds: null", "'stats_interval_seconds' must be a number of seconds"),
])
def test_invalid_preview_and_stats(tmp_path, line, expected):
    assert expected in error_for(tmp_path, VALID + line + "\n")


@pytest.mark.parametrize("n", [1, 4, 8])
def test_max_hands_up_to_8(tmp_path, n):
    assert load_config(write(tmp_path, with_line("max_hands", n))).max_hands == n


# --- host ----------------------------------------------------------------

def test_host_defaults_to_this_computer_only(tmp_path):
    assert load_config(write(tmp_path, VALID)).host == "127.0.0.1"


@pytest.mark.parametrize("value", ["0.0.0.0", "192.168.1.20", "localhost"])
def test_host_valid(tmp_path, value):
    assert load_config(write(tmp_path, VALID + f"host: {value}\n")).host == value


@pytest.mark.parametrize("value", ["''", "'   '"])
def test_host_empty(tmp_path, value):
    assert "'host' must not be empty" in error_for(tmp_path, VALID + f"host: {value}\n")


@pytest.mark.parametrize("value", ["8765", "true", "null", "[127.0.0.1]"])
def test_host_wrong_type(tmp_path, value):
    assert "'host' must be an address (text)" in error_for(tmp_path, VALID + f"host: {value}\n")


# --- out of range --------------------------------------------------------

@pytest.mark.parametrize("key, value", [
    ("source", "-1"),
    ("source", "''"),
    ("max_hands", "0"),
    ("width", "0"),
    ("height", "-720"),
    ("fps", "0"),
    ("port", "0"),
    ("port", "65536"),
    ("hold_seconds", "0"),
    ("hold_radius", "0"),
    ("hold_radius", "1.5"),
    ("model_path", "''"),
])
def test_out_of_range(tmp_path, key, value):
    assert f"'{key}'" in error_for(tmp_path, with_line(key, value))


# --- broken files --------------------------------------------------------

def test_file_not_found(tmp_path):
    with pytest.raises(ConfigError, match="file not found"):
        load_config(tmp_path / "nope.yaml")


def test_invalid_yaml(tmp_path):
    assert "not valid YAML" in error_for(tmp_path, "port: [8765\n")


@pytest.mark.parametrize("text", ["", "- 1\n- 2\n", "just text\n"])
def test_not_a_mapping(tmp_path, text):
    assert "expected 'key: value' lines" in error_for(tmp_path, text)


# --- main.py -------------------------------------------------------------

def run_main(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / "main.py"), *args],
        capture_output=True, text=True, cwd=ROOT,
    )


def test_main_missing_video_short_message_no_traceback(tmp_path):
    text = with_line("source", "nothing_here.avi")
    text = with_line_in(text, "model_path", str(ROOT / "models" / "hand_landmarker.task"))
    r = run_main("--config", str(write(tmp_path, text)))
    assert r.returncode == 1
    assert "max_hands" in r.stdout                      # settings were printed
    assert "Video file not found" in r.stderr
    assert "Traceback" not in r.stderr + r.stdout


def test_main_bad_config_short_message_no_traceback(tmp_path):
    r = run_main("--config", str(write(tmp_path, with_line("port", "70000"))))
    assert r.returncode == 2
    assert "'port' must be from 1 to 65535" in r.stderr
    assert "Traceback" not in r.stderr + r.stdout


def test_main_missing_model(tmp_path):
    r = run_main("--config", str(write(tmp_path, VALID)))
    assert r.returncode == 1
    assert "Model file not found" in r.stderr
    assert "Traceback" not in r.stderr + r.stdout
