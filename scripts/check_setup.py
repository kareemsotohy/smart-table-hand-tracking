"""Check that this computer is ready to run the hand tracker.

    python scripts/check_setup.py                      # everything, with config.yaml
    python scripts/check_setup.py --no-source          # skip opening the camera
    python scripts/check_setup.py --games "C:\\games"   # also check the games folder

Checks, in order: the Python version, that it runs inside the project's
virtual environment, the installed packages, config.yaml, the model file
(SHA-256 checksum), the camera / video file / network camera from the config
(opened and one image read), that the WebSocket port is free, and optionally
the games folder and the game server's port.

Prints one line per check (OK / FAIL / WARN) with what to do for each
failure. Exit code 0 when nothing failed, 1 otherwise. start_table.bat runs it
before starting the tracker.
"""

import argparse
import importlib.metadata
import os
import re
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PYTHON = (3, 13)
GAMES_PORT = 8000           # adapter/dev_server.py default


@dataclass
class Result:
    name: str
    status: str             # "OK", "FAIL" or "WARN"
    message: str
    fix: str = ""


def ok(name, message):
    return Result(name, "OK", message)


def fail(name, message, fix):
    return Result(name, "FAIL", message, fix)


def warn(name, message, fix=""):
    return Result(name, "WARN", message, fix)


# --- the checks -------------------------------------------------------------------

def check_python(version_info=sys.version_info):
    have = f"{version_info[0]}.{version_info[1]}.{version_info[2]}"
    if tuple(version_info[:2]) == PYTHON:
        return ok("Python", f"Python {have}")
    return fail("Python", f"Python {have}, but {PYTHON[0]}.{PYTHON[1]} is needed",
                "Install Python 3.13 from python.org, then create the venv again: "
                "py -3.13 -m venv .venv")


def check_venv(prefix=sys.prefix, base_prefix=sys.base_prefix, root=ROOT):
    venv = Path(root) / ".venv"
    if prefix == base_prefix:
        if not venv.is_dir():
            return fail("Virtual environment", "no .venv folder in the project",
                        "py -3.13 -m venv .venv, then "
                        ".venv\\Scripts\\python.exe -m pip install -r requirements.txt")
        return fail("Virtual environment", "not running inside .venv",
                    "Run with .venv\\Scripts\\python.exe, or activate it first: "
                    ".venv\\Scripts\\activate")
    if Path(prefix).resolve() != venv.resolve():
        return warn("Virtual environment", f"running in another venv: {prefix}",
                    "The project's own venv is .venv in the project folder.")
    return ok("Virtual environment", f"{prefix}")


def read_pins(requirements=ROOT / "requirements.txt"):
    """{package: version} for the 'name==version' lines of requirements.txt."""
    pins = {}
    for line in Path(requirements).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s#;]+)", line)
        if m:
            pins[m.group(1)] = m.group(2)
    return pins


def check_packages(pins=None, version=importlib.metadata.version):
    pins = read_pins() if pins is None else pins
    missing, wrong = [], []
    for name, want in pins.items():
        try:
            have = version(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
            continue
        if have != want:
            wrong.append(f"{name} {have} (needs {want})")
    fix = ".venv\\Scripts\\python.exe -m pip install -r requirements.txt"
    if missing:
        return fail("Packages", "not installed: " + ", ".join(missing), fix)
    if wrong:
        return warn("Packages", "other versions than tested: " + "; ".join(wrong), fix)
    return ok("Packages", f"{len(pins)} packages at the tested versions")


def check_config(path):
    """(Result, Config or None)."""
    from config import ConfigError, load_config
    try:
        config = load_config(path)
    except ConfigError as e:
        return fail("Config", str(e).replace("\n", "\n         "),
                    f"Fix {path} (every key: docs/config-reference.md)"), None
    return ok("Config", f"{path} is valid"), config


def check_model(model_path, checksum_file=ROOT / "models" / "hand_landmarker.task.sha256"):
    from download_model import expected_sha256, sha256_of
    model_path = Path(model_path)
    if not model_path.is_file():
        return fail("Model file", f"not found: {model_path}",
                    ".venv\\Scripts\\python.exe scripts\\download_model.py")
    try:
        expected = expected_sha256(checksum_file)
    except (OSError, ValueError) as e:
        return warn("Model file", f"{model_path} exists, but the checksum cannot be read: {e}")
    if model_path.resolve() != (ROOT / "models" / "hand_landmarker.task").resolve():
        return warn("Model file", f"{model_path} exists (another file than the project's "
                    "model: checksum not compared)")
    if sha256_of(model_path) != expected:
        return fail("Model file", f"{model_path} is damaged (wrong SHA-256 checksum)",
                    ".venv\\Scripts\\python.exe scripts\\download_model.py --force")
    return ok("Model file", f"{model_path.name}, checksum verified")


def check_source(config, make_source=None):
    """Open the configured source and read one image."""
    from capture import CaptureError, VideoSource
    from config import redact_source, source_kind
    kind = source_kind(config.source)
    shown = redact_source(config.source)
    names = {"camera": f"Camera {shown}", "file": f"Video file {shown}",
             "stream": f"Network camera {shown}"}
    name = "Source"
    if kind == "file" and not Path(config.source).is_file():
        return fail(name, f"video file not found: {shown}",
                    "Fix 'source' in config.yaml (a path relative to config.yaml), or use "
                    "source: 0 for the first webcam.")
    if make_source is None:
        def make_source(cfg):
            return VideoSource.from_config(cfg, warn=lambda message: None)
    video = make_source(config)
    try:
        video.open()
        if kind == "stream" and video.connected is not True:
            return fail(name, f"{names[kind]} did not send an image",
                        "Check the address, user and password in 'source', that the camera "
                        "is on and on the same network (open the URL in VLC to test). "
                        "docs/camera-setup.md")
        frame = video.read()
        if frame is None or frame.image is None:
            return fail(name, f"{names[kind]} opened but sent no image",
                        "Close other programs that use the camera (Camera app, Teams, Zoom), "
                        "or try another index in 'source'.")
        h, w = frame.image.shape[:2]
        return ok(name, f"{names[kind]}: {w}x{h} image received")
    except CaptureError as e:
        fix = {"camera": "Plug the camera in, close other programs that use it (Camera "
                         "app, Teams, Zoom), or try source: 1 in config.yaml.",
               "file": "The file may be damaged or in a format OpenCV cannot read; try an "
                       ".mp4 (H.264) or .avi file.",
               "stream": "Check the camera's address and network (docs/camera-setup.md)."}
        return fail(name, str(e), fix[kind])
    except Exception as e:                      # e.g. an OpenCV error: report, don't crash
        return fail(name, f"{names[kind]}: {type(e).__name__}: {e}",
                    "Check 'source' in config.yaml (docs/config-reference.md).")
    finally:
        video.close()


def port_free(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def check_port(name, host, port, is_free=port_free, what="the tracker"):
    if is_free(host, port):
        return ok(name, f"port {port} on {host} is free")
    return fail(name, f"port {port} on {host} is in use",
                f"Another program (maybe {what}, already running) uses it. Close it, or set "
                "another 'port' in config.yaml (and the games' url).")


def check_games(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return fail("Games folder", f"not found: {folder}",
                    "Give the folder that holds the games' .html files.")
    # Only the folder itself, as dev_server.py --games serves and lists it
    pages = [p for p in folder.iterdir() if p.suffix.lower() in (".html", ".htm")]
    if not pages:
        return fail("Games folder", f"no .html files in {folder}",
                    "Give the folder that holds the games' .html files.")
    return ok("Games folder", f"{len(pages)} HTML page(s) in {folder}")


# --- running them --------------------------------------------------------------

def run_checks(config_path, *, games=None, check_source_too=True, deps=None):
    """All checks; later checks that need an earlier one are skipped when it failed.
    deps: replacements for tests (make_source, is_free, version_info, prefix,
    base_prefix, version)."""
    deps = deps or {}
    results = [
        check_python(deps.get("version_info", sys.version_info)),
        check_venv(deps.get("prefix", sys.prefix), deps.get("base_prefix", sys.base_prefix)),
        check_packages(deps.get("pins"), deps.get("version", importlib.metadata.version)),
    ]
    if results[2].status == "FAIL":
        results.append(warn("Config", "skipped: packages missing"))
        return results
    result, config = check_config(config_path)
    results.append(result)
    if config is None:
        return results
    results.append(check_model(config.model_path, deps.get("checksum_file",
                                                           ROOT / "models" /
                                                           "hand_landmarker.task.sha256")))
    if check_source_too:
        results.append(check_source(config, deps.get("make_source")))
    else:
        results.append(warn("Source", "not checked (--no-source)"))
    is_free = deps.get("is_free", port_free)
    results.append(check_port("WebSocket port", config.host, config.port, is_free))
    if games is not None:
        results.append(check_games(games))
        results.append(check_port("Game server port", "127.0.0.1", GAMES_PORT, is_free,
                                  what="the game server"))
    return results


def report(results, out=sys.stdout):
    for r in results:
        print(f"  [{r.status:<4}] {r.name}: {r.message}", file=out)
        if r.fix and r.status != "OK":
            print(f"         -> {r.fix}", file=out)
    failed = [r for r in results if r.status == "FAIL"]
    if failed:
        print(f"{len(failed)} check(s) failed. Fix them and run this again.", file=out)
    else:
        print("All checks passed.", file=out)
    return 1 if failed else 0


def main(argv=None, out=sys.stdout, deps=None):
    parser = argparse.ArgumentParser(description="Check that the tracker can run here")
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--games", type=Path, default=None,
                        help="also check this games folder and the game server port")
    parser.add_argument("--no-source", action="store_true",
                        help="do not open the camera / video / network camera")
    args = parser.parse_args(argv)
    if "OPENCV_LOG_LEVEL" not in os.environ:
        os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
    print("Checking the setup...", file=out)
    results = run_checks(args.config, games=args.games, check_source_too=not args.no_source,
                         deps=deps)
    return report(results, out)


if __name__ == "__main__":
    sys.exit(main())
