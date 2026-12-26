# Third-party notices

This project's own code is under the MIT licence ([LICENSE](LICENSE)). It
uses the third-party software and the model listed below, which keep their
own licences. Nothing here is copied into this repository except the
MediaPipe model file.

The licences were read from the metadata of the installed packages
(`importlib.metadata`: the `License-Expression`, `License` and classifier
fields, and the licence files in each package's `.dist-info`) in the tested
environment: Windows, Python 3.13, the versions in
[constraints.txt](constraints.txt). Each installed package's full licence
text is in `.venv\Lib\site-packages\<package>-<version>.dist-info\licenses\`
(or `LICENSE` in that folder).

## The hand model

| Item | Licence | Source |
|---|---|---|
| MediaPipe Hand Landmarker model, `models/hand_landmarker.task` ("HandLandmarker (full)", float16, version 1; SHA-256 `fbc2a300...cde1`, full value in `models/hand_landmarker.task.sha256`) | Apache License 2.0 | Google. Model card "Model Card Hand Tracking (Lite_Full) with Fairness Oct 2021", linked as "Model card" from the [MediaPipe Hand Landmarker page](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker): "LICENSED UNDER Apache License, Version 2.0". The model card is hosted at [huggingface.co/litert-community/MediaPipe-HandLandmarker-Full](https://huggingface.co/litert-community/MediaPipe-HandLandmarker-Full). The file is downloaded from Google's model storage (`storage.googleapis.com/mediapipe-models/...`, see `scripts/download_model.py`) |

The model card also describes the model's intended use, its limits and a
fairness evaluation; read it before relying on the model for new uses.

## Python packages: running the tracker

Installed by `pip install -r requirements.txt`. "Needed by" says why a
package is there.

| Package | Version | Licence | Needed by |
|---|---|---|---|
| mediapipe | 1.4.0 | Apache-2.0 (with NOTICE file) | this project: hand detection |
| opencv-contrib-python | 5.1.0.95 | Apache-2.0; the wheel also contains third-party libraries, see below | this project: camera, video, drawing; mediapipe |
| websockets | 17.4 | BSD-3-Clause | this project: WebSocket server |
| PyYAML | 6.0.5 | MIT | this project: config and labels files |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | this project, mediapipe, opencv, matplotlib |
| absl-py | 2.5.1 | Apache-2.0 | mediapipe |
| certifi | 2026.11.20 | MPL-2.0 | mediapipe |
| flatbuffers | 25.12.19 | Apache-2.0 | mediapipe |
| sounddevice | 0.5.6 | MIT | mediapipe (not used by this project) |
| cffi | 2.1.1 | MIT-0 | sounddevice |
| pycparser | 3.12 | BSD-3-Clause | cffi |
| matplotlib | 3.11.2 | Matplotlib licence (PSF-based; classifier "Python Software Foundation License"); bundled DejaVu and STIX fonts under their own licences | mediapipe (not used by this project) |
| contourpy | 1.4.0 | BSD-3-Clause | matplotlib |
| cycler | 0.12.1 | BSD | matplotlib |
| fonttools | 4.69.1 | MIT | matplotlib |
| kiwisolver | 1.5.1 | BSD | matplotlib |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | matplotlib, pytest |
| pillow | 13.0.0 | MIT-CMU | matplotlib |
| pyparsing | 3.3.4 | MIT | matplotlib |
| python-dateutil | 4.0.0 | BSD-3-Clause | matplotlib |
| tzdata | 2026.6 | Apache-2.0 | python-dateutil |

### Inside the OpenCV wheel

`opencv-contrib-python` ships prebuilt libraries in its `cv2/` folder,
listed with their licences in `cv2/LICENSE-3RD-PARTY.txt` of the installed
package. Among them is **FFmpeg**
(`cv2/opencv_videoio_ffmpeg510_64.dll`, used to read video files and network
streams), under the **GNU LGPL 2.1**, plus libvpx, libpng, zlib, freetype,
dav1d, opus, speex and others under BSD-style or similar licences. This
project uses FFmpeg only through OpenCV and does not change it. If you
redistribute a packaged installation (with `.venv`), include
`cv2/LICENSE-3RD-PARTY.txt` and `cv2/LICENSE.txt`.

## Python packages: tests and development only

Not needed to run the tracker or the games.

| Package | Version | Licence | Needed by |
|---|---|---|---|
| pytest | 9.2.0 | MIT | the tests (`requirements.txt`) |
| pluggy | 1.7.0 | MIT | pytest |
| iniconfig | 2.3.1 | MIT | pytest |
| Pygments | 2.21.0 | BSD-2-Clause | pytest |
| colorama | 0.4.6 | BSD | pytest (Windows) |
| playwright | 1.66.1 | Apache-2.0 | browser tests of the adapter (`adapter/requirements-test.txt`) |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | playwright |

`python -m playwright install chromium` downloads a Chromium build for the
browser tests; Chromium is under the BSD-3-Clause licence plus the licences
of its components (listed in the browser at `chrome://credits`).

## Not distributed with this project

- **Python** itself (PSF License), installed separately from python.org.
- **Google Chrome / Microsoft Edge**, used to run the games: their own terms.
- **The games** belong to the game team and are not part of this repository.
