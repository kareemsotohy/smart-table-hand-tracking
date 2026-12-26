"""Check the MediaPipe hand model file, or download it from Google if it is missing.

    python scripts/download_model.py            # download only if missing or wrong
    python scripts/download_model.py --check    # only check, never download
    python scripts/download_model.py --force    # download again

The model (models/hand_landmarker.task) is included in the repository, so
normally there is nothing to download: this script then only checks it. It
compares the file's SHA-256 checksum with models/hand_landmarker.task.sha256
(stored in the repository). A missing or damaged file is downloaded from the
official MediaPipe model storage, checked, and only then put in place.

Exit code 0: the model is there and correct. 1: it is not (and could not be
downloaded).
"""

import argparse
import hashlib
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "hand_landmarker.task"
CHECKSUM_FILE = ROOT / "models" / "hand_landmarker.task.sha256"
# HandLandmarker (full), float16, version 1: the "Latest" model linked from
# https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker
URL = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
       "hand_landmarker/float16/1/hand_landmarker.task")
TIMEOUT_S = 60


def expected_sha256(checksum_file=CHECKSUM_FILE):
    """The checksum from the .sha256 file ("<hex>  <name>", as sha256sum writes it)."""
    text = Path(checksum_file).read_text(encoding="utf-8").split()
    if not text or len(text[0]) != 64:
        raise ValueError(f"{checksum_file}: expected a 64-character SHA-256 checksum")
    return text[0].lower()


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def is_valid(path, expected):
    return Path(path).is_file() and sha256_of(path) == expected


def download(url, dest, expected, opener=urllib.request.urlopen, out=sys.stdout):
    """Download url to dest through a temporary file; dest is replaced only if
    the checksum matches. Raises OSError (network) or ValueError (checksum)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            with opener(url, timeout=TIMEOUT_S) as response:
                total = 0
                for block in iter(lambda: response.read(1 << 20), b""):
                    tmp.write(block)
                    total += len(block)
            print(f"Downloaded {total / 2**20:.1f} MB", file=out)
        except BaseException:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
            raise
    got = sha256_of(tmp_path)
    if got != expected:
        tmp_path.unlink(missing_ok=True)
        raise ValueError(f"checksum mismatch: expected {expected}, got {got}. "
                         "The download is damaged or the file has changed; nothing was saved.")
    tmp_path.replace(dest)


def main(argv=None, *, opener=urllib.request.urlopen, out=sys.stdout):
    parser = argparse.ArgumentParser(description="Check or download the hand model file")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="only check, never download")
    group.add_argument("--force", action="store_true", help="download even if the file is fine")
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--checksum-file", type=Path, default=CHECKSUM_FILE)
    parser.add_argument("--url", default=URL)
    args = parser.parse_args(argv)

    def say(text):
        print(text, file=out, flush=True)

    try:
        expected = expected_sha256(args.checksum_file)
    except (OSError, ValueError) as e:
        say(f"Cannot read the checksum: {e}")
        return 1

    if not args.force:
        if is_valid(args.model, expected):
            say(f"Model OK: {args.model} (SHA-256 {expected[:12]}...)")
            return 0
        problem = "missing" if not args.model.is_file() else "damaged (wrong checksum)"
        say(f"Model {problem}: {args.model}")
        if args.check:
            say("Run: python scripts/download_model.py")
            return 1

    say(f"Downloading {args.url}")
    try:
        download(args.url, args.model, expected, opener=opener, out=out)
    except ValueError as e:
        say(f"Download failed: {e}")
        return 1
    except OSError as e:
        say(f"Download failed: {e}. Check the internet connection (or a proxy), or copy "
            f"hand_landmarker.task from another computer into {args.model.parent}.")
        return 1
    say(f"Model OK: {args.model} (checksum verified)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
