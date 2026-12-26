"""Browser tests for calibration, off-table hands, the iframe guard and listener detection.

Same setup and skipping as test_adapter_browser.py (Playwright + a scripted sender):

    python -m pytest adapter/tests -v
"""

import json
import time

import pytest

pytest.importorskip("playwright.sync_api")

# Fixtures (browser, sender, open_page) come from conftest.py.
from browser_helpers import HEIGHT, SCRIPT_URL, WIDTH  # noqa: E402

HOLD_MS = 300                       # short calibration hold for the tests
INSET = 0.05                        # the default calibInsetPct: markers at 5 % / 95 %
MARKERS = [(INSET, INSET), (1 - INSET, INSET), (1 - INSET, 1 - INSET), (INSET, 1 - INSET)]


# --- camera arrangements: screen point (0-1) -> where the camera sees it (0-1) -----------

def rotated(x, y):
    """Camera turned 90 degrees, seeing the table in its middle part."""
    return 0.2 + 0.6 * (1 - y), 0.15 + 0.7 * x


def mirrored(x, y):
    """Camera image mirrored left-right (a webcam facing the user)."""
    return 0.85 - 0.7 * x, 0.1 + 0.8 * y


def skewed(x, y):
    """Camera looking at the table at an angle: a true perspective distortion."""
    w = 1 + 0.2 * x + 0.1 * y
    return (0.2 + 0.5 * x + 0.1 * y) / w, (0.15 + 0.05 * x + 0.6 * y) / w


# --- helpers ----------------------------------------------------------------------

def state(p):
    return p.js("HandAdapter.calibrationState")


def start_calibration(p, mode=None):
    p.js("(m) => { HandAdapter.calibrate(m || undefined); }", mode)
    p.wait("HandAdapter.calibrating !== null")


def hold_corners(p, sender, camera, hand=1):
    """Rest a hand on each marker as the camera would see it; return when stored."""
    for step, (mx, my) in enumerate(MARKERS):
        sender.set_hands({hand: camera(mx, my)})
        p.wait(f"HandAdapter.calibrating === null || HandAdapter.calibrationState.step > {step}",
               timeout=4)
    sender.set_hands({})
    p.wait("HandAdapter.calibrating === null")


def screen_px(p, sender, cam_point, hand=7):
    """Where a hand at this camera point ends up, in pixels."""
    sender.set_hands({hand: cam_point})
    p.wait(f"HandAdapter.hands.some(h => h.id === {hand})")
    time.sleep(0.1)
    h = p.js(f"HandAdapter.hands.find(h => h.id === {hand})")
    sender.set_hands({})
    return h["x"] * WIDTH, h["y"] * HEIGHT


def toast(p):
    return p.js("(() => { const t = document.querySelector('[data-hand-adapter]').shadowRoot"
                ".querySelector('.toast'); return t.hidden ? null : t.textContent; })()")


def press(p, key):
    p.page.keyboard.press(key)
    time.sleep(0.05)


def page_file(tmp_path, name, body, head=""):
    """A small page with the adapter first in <head>, as the README says."""
    path = tmp_path / name
    path.write_text(f"""<!DOCTYPE html><html><head>
<script src="{SCRIPT_URL}"></script>{head}
<style>body {{ margin: 0; font: 16px sans-serif; }}
.t {{ position: absolute; width: 160px; height: 100px; background: #ddd; }}</style>
</head><body>{body}</body></html>""", encoding="utf-8")
    return path.as_uri()


# --- calibration geometry ---------------------------------------------------------------

@pytest.mark.parametrize("camera", [rotated, mirrored, skewed], ids=lambda f: f.__name__)
def test_calibration_maps_corners_and_centre(open_page, sender, camera):
    p = open_page(calibHoldMs=HOLD_MS)
    start_calibration(p)
    hold_corners(p, sender, camera)
    assert toast(p) == "Calibration saved"
    cal = p.js("HandAdapter.getCalibration()")
    assert cal["screen"] == [{"x": x, "y": y} for x, y in MARKERS]
    # The markers, and beyond them the real screen corners, within 1 px.
    for sx, sy in MARKERS + [(0, 0), (1, 0), (1, 1), (0, 1)]:
        x, y = screen_px(p, sender, camera(sx, sy))
        assert abs(x - sx * WIDTH) <= 1 and abs(y - sy * HEIGHT) <= 1, (sx, sy, x, y)
    x, y = screen_px(p, sender, camera(0.5, 0.5))
    assert abs(x - WIDTH / 2) <= 1 and abs(y - HEIGHT / 2) <= 1


def test_mirror_x_is_ignored_once_calibrated(open_page, sender):
    p = open_page(calibHoldMs=HOLD_MS, mirrorX=True)
    start_calibration(p)
    hold_corners(p, sender, mirrored)
    x, _ = screen_px(p, sender, mirrored(0.25, 0.5))
    assert abs(x - 250) <= 1


def test_set_transform_still_overrides_the_calibration(open_page, sender):
    p = open_page(calibHoldMs=HOLD_MS)
    start_calibration(p)
    hold_corners(p, sender, rotated)
    p.js("HandAdapter.setTransform(({x, y}) => ({x: x / 2, y}))")
    assert screen_px(p, sender, (0.5, 0.5)) == (250, 350)


# --- the procedure ----------------------------------------------------------------------

def test_unstable_samples_restart_the_corner(open_page, sender):
    p = open_page(calibHoldMs=600)
    start_calibration(p)
    end = time.monotonic() + 1.5
    flip = False
    while time.monotonic() < end:                      # 0.05 apart: more than calibMaxSpread
        sender.set_hands({1: (0.30 + (0.05 if flip else 0), 0.30)})
        flip = not flip
        time.sleep(0.15)
    s = state(p)
    assert s["step"] == 0 and s["restarts"] > 0
    sender.set_hands({1: (0.30, 0.30)})                # now steady
    p.wait("HandAdapter.calibrationState.step === 1", timeout=3)


def test_space_takes_the_current_point_and_the_progress_ring_fills(open_page, sender):
    p = open_page(calibHoldMs=20_000)
    start_calibration(p)
    sender.set_hands({1: (0.2, 0.25)})
    ring = ("Number(document.querySelector('[data-hand-adapter]').shadowRoot"
            ".querySelector('.marker').dataset.progress)")
    p.wait(f"{ring} > 0")                              # the ring starts filling ...
    assert p.js(ring) < 0.1                            # ... slowly: 20 s for a full ring
    camera = [(0.2, 0.25), (0.8, 0.2), (0.85, 0.8), (0.15, 0.75)]
    for step, point in enumerate(camera):
        sender.set_hands({1: point})
        time.sleep(0.15)
        press(p, "Space")
        if step < 3:
            assert state(p)["step"] == step + 1
    p.wait("HandAdapter.calibrating === null")
    got = [v for c in p.js("HandAdapter.getCalibration().camera") for v in (c["x"], c["y"])]
    assert got == pytest.approx([v for pt in camera for v in pt], abs=1e-6)


def test_escape_cancels(open_page, sender):
    p = open_page(calibHoldMs=60_000)
    start_calibration(p)
    sender.set_hands({1: (0.2, 0.2)})
    time.sleep(0.2)
    press(p, "Space")
    press(p, "Escape")
    assert p.js("HandAdapter.calibrating") is None
    assert p.js("HandAdapter.getCalibration()") is None
    assert toast(p) == "Calibration cancelled"
    assert p.js("document.querySelector('[data-hand-adapter]').shadowRoot.querySelector('.calib')") is None


def test_backspace_goes_back_one_corner(open_page, sender):
    p = open_page(calibHoldMs=60_000)
    start_calibration(p)
    for point in [(0.2, 0.2), (0.5, 0.5)]:             # the second one is wrong
        sender.set_hands({1: point})
        time.sleep(0.15)
        press(p, "Space")
    press(p, "Backspace")
    assert state(p)["step"] == 1
    p.wait("document.querySelector('[data-hand-adapter]').shadowRoot"
           ".querySelector('.marker').dataset.corner === '1'")
    for point in [(0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]:
        sender.set_hands({1: point})
        time.sleep(0.15)
        press(p, "Space")
    p.wait("HandAdapter.calibrating === null")
    got = [v for c in p.js("HandAdapter.getCalibration().camera") for v in (c["x"], c["y"])]
    assert got == pytest.approx([0.2, 0.2, 0.8, 0.2, 0.8, 0.8, 0.2, 0.8], abs=1e-6)


@pytest.mark.parametrize("points, words", [
    ([(0.1, 0.1), (0.5, 0.1), (0.9, 0.1), (0.5, 0.9)], "in one line"),
    ([(0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)], "crossed"),
    ([(0.1, 0.1), (0.1, 0.9), (0.9, 0.9), (0.9, 0.1)], None),    # mirrored order: allowed
], ids=["collinear", "twisted", "mirrored-order"])
def test_bad_corner_sets_are_rejected_and_restart(open_page, sender, points, words):
    p = open_page(calibHoldMs=60_000)
    start_calibration(p)
    for point in points:
        sender.set_hands({1: point})
        time.sleep(0.15)
        press(p, "Space")
    if words is None:                                  # a mirrored camera is fine
        assert p.js("HandAdapter.calibrating") is None
        assert p.js("HandAdapter.getCalibration()") is not None
        return
    s = state(p)
    assert p.js("HandAdapter.calibrating") == "corners"
    assert s["step"] == 0 and words in s["lastError"]
    assert p.js("HandAdapter.getCalibration()") is None
    assert "Calibration failed" in toast(p) and "top-left" in toast(p)
    # The same through the API: a clear error.
    message = p.js("""(pts) => { try {
        HandAdapter.setCalibration({camera: pts.map(([x, y]) => ({x, y})),
                                    screen: [{x:0,y:0},{x:1,y:0},{x:1,y:1},{x:0,y:1}]});
        return null; } catch (e) { return e.message; } }""", points)
    assert message.startswith("calibration rejected:") and words in message


# --- storage ----------------------------------------------------------------------------

CAL = {"camera": [{"x": 0.2, "y": 0.2}, {"x": 0.8, "y": 0.25},
                  {"x": 0.75, "y": 0.8}, {"x": 0.25, "y": 0.85}],
       "screen": [{"x": 0.05, "y": 0.05}, {"x": 0.95, "y": 0.05},
                  {"x": 0.95, "y": 0.95}, {"x": 0.05, "y": 0.95}]}


def test_calibration_survives_a_reload(open_page, sender):
    p = open_page()
    p.js(f"HandAdapter.setCalibration({json.dumps(CAL)}); null")
    stored = json.loads(p.js("localStorage.getItem('handAdapter.calibration.v1')"))
    assert stored["camera"] == CAL["camera"] and stored["screen"] == CAL["screen"]
    assert (stored["screenWidth"], stored["screenHeight"]) == (WIDTH, HEIGHT)
    assert stored["createdAt"] and len(stored["matrix"]) == 9
    before = p.js("HandAdapter.getCalibration()")
    p.page.reload()
    p.wait("HandAdapter.status === 'connected'")
    assert p.js("HandAdapter.getCalibration()") == before
    x, y = screen_px(p, sender, (0.2, 0.2))
    assert abs(x - 50) <= 1 and abs(y - 35) <= 1
    p.js("HandAdapter.clearCalibration(); null")
    assert p.js("localStorage.getItem('handAdapter.calibration.v1')") is None
    p.page.reload()
    p.wait("HandAdapter.status === 'connected'")
    assert p.js("HandAdapter.getCalibration()") is None


def test_export_and_import(open_page, sender):
    p = open_page()
    p.js(f"HandAdapter.setCalibration({json.dumps(CAL)}); null")
    text = p.js("HandAdapter.exportCalibration()")
    assert isinstance(text, str) and json.loads(text)["camera"] == CAL["camera"]
    p.js("HandAdapter.clearCalibration(); null")
    assert p.js("HandAdapter.exportCalibration()") == "null"
    p.js("(t) => { HandAdapter.importCalibration(t); }", text)
    assert p.js("HandAdapter.exportCalibration()") == text
    error = p.js("() => { try { HandAdapter.importCalibration('{\"camera\": 1}'); }"
                 " catch (e) { return e.message; } }")
    assert "4 points" in error
    assert p.js("HandAdapter.exportCalibration()") == text      # unchanged after a bad import


def test_a_bad_stored_calibration_is_ignored_with_a_warning(open_page, sender):
    p = open_page()
    p.js("localStorage.setItem('handAdapter.calibration.v1', '{\"camera\": []}')")
    p.page.reload()
    p.wait("HandAdapter.status === 'connected'")
    assert p.js("HandAdapter.getCalibration()") is None


# --- triggers and test mode ----------------------------------------------------------------

def test_url_parameter_and_shortcut_start_calibration(open_page, sender):
    p = open_page()
    p.page.goto(p.page.url + "?calibrate")
    p.wait("HandAdapter.calibrating === 'corners'")
    press(p, "Escape")
    assert p.js("HandAdapter.calibrating") is None
    press(p, "Control+Alt+KeyC")
    assert p.js("HandAdapter.calibrating") == "corners"
    press(p, "Escape")


def test_test_mode_shows_a_grid_and_a_dot_per_hand(open_page, sender):
    p = open_page(mode="all")
    p.page.goto(p.page.url + "?calibrate=test")
    p.wait("HandAdapter.calibrating === 'test'")
    sender.set_hands({1: (0.25, 0.5), 2: (0.75, 0.5)})
    p.wait("document.querySelector('[data-hand-adapter]').shadowRoot"
           ".querySelectorAll('.dot:not([hidden])').length === 2")
    root = "document.querySelector('[data-hand-adapter]').shadowRoot"
    assert p.js(f"{root}.querySelector('.calib.test') !== null")
    assert p.js(f"{root}.querySelectorAll('.calib .marker').length") == 4
    time.sleep(0.8)                                       # no clicks while it is open
    assert p.events("click") == []
    press(p, "Escape")
    assert p.js(f"{root}.querySelector('.calib')") is None


def test_no_page_events_while_calibrating(open_page, sender):
    p = open_page(calibHoldMs=60_000)
    start_calibration(p)
    sender.set_hands({1: p.center("#btn1")})
    time.sleep(1.2)
    assert p.events("pointerdown") == [] and p.count("#btn1") == 0
    press(p, "Escape")


# --- off-table hands ----------------------------------------------------------------------

def test_hands_mapped_off_the_table_are_ignored(open_page, sender):
    p = open_page()
    # Camera 0.3-0.7 covers the screen: a camera x of 0.1 maps to -0.45, off the table.
    p.js("""HandAdapter.setCalibration({
        camera: [{x:.3,y:.3},{x:.7,y:.3},{x:.7,y:.7},{x:.3,y:.7}],
        screen: [{x:0,y:0},{x:1,y:0},{x:1,y:1},{x:0,y:1}]}); null""")
    btn = p.center("#btn1")
    cam_on_btn = (0.3 + 0.4 * btn[0], 0.3 + 0.4 * btn[1])
    sender.set_hands({1: (0.1, cam_on_btn[1])})        # first, but off the table
    p.wait("HandAdapter.hands.length === 1")
    time.sleep(0.2)
    sender.set_hands({1: (0.1, cam_on_btn[1]), 2: cam_on_btn})
    p.wait("HandAdapter.hands.length === 2")
    hands = {h["id"]: h for h in p.js("HandAdapter.hands")}
    assert hands[1]["offTable"] and not hands[1]["active"]
    assert not hands[2]["offTable"] and hands[2]["active"]          # mode "first" skips 1
    assert p.js("document.querySelector('[data-hand-adapter]').shadowRoot"
                ".querySelector('.dot[data-hand=\"1\"]').classList.contains('ignored')")
    assert p.events(pointer_id=101) == []
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=3)
    # Just inside the margin still counts as on the table.
    sender.set_hands({3: (0.3 - 0.4 * 0.015, 0.5)})
    p.wait("HandAdapter.hands.some(h => h.id === 3)")
    assert not p.js("HandAdapter.hands.find(h => h.id === 3).offTable")
    sender.set_hands({})


# --- iframe guard --------------------------------------------------------------------------

def test_adapter_does_nothing_inside_an_iframe(open_page, sender, tmp_path):
    inner = (f'<script src="{SCRIPT_URL}"></script>'
             '<button id=b style="width:200px;height:80px">inner</button>')
    url = page_file(tmp_path, "outer.html",
                    f"<iframe id=frame srcdoc='{inner}' style='width:400px;height:200px'></iframe>")
    p = open_page(url=url)
    frame = p.page.frame_locator("#frame")
    frame.locator("#b").wait_for()
    inner_frame = p.page.frames[1]
    assert inner_frame.evaluate("typeof window.HandAdapter") == "undefined"
    assert inner_frame.evaluate("document.querySelectorAll('[data-hand-adapter]').length") == 0
    assert p.js("document.querySelectorAll('[data-hand-adapter]').length") == 1
    assert p.warnings == []                            # not even "loaded twice"


# --- listener detection --------------------------------------------------------------------

LISTENER_BODY = """
<div id=pd class=t style="left:20px;top:20px">pointerdown only</div>
<div id=grab class=t style="left:220px;top:20px;cursor:grab">grab cursor</div>
<div id=tn class=t style="left:420px;top:20px;touch-action:none">pointerdown, touch-action none</div>
<div id=inline class=t style="left:620px;top:20px" onclick="window.hits.inline++">inline onclick</div>
<div id=prop class=t style="left:20px;top:220px">el.onpointerup = fn</div>
<div id=none class=t style="left:220px;top:220px">no listener</div>
<div id=ign class=t style="left:420px;top:220px" data-hand-ignore>ignored</div>
<script>
  window.hits = {pd: 0, grab: 0, tn: 0, inline: 0, prop: 0, body: 0};
  document.getElementById('pd').addEventListener('pointerdown', () => hits.pd++);
  const g = document.getElementById('grab');
  g.addEventListener('pointerdown', () => hits.grab++);
  g.addEventListener('click', () => hits.grab++);
  document.getElementById('tn').addEventListener('pointerdown', () => hits.tn++);
  document.getElementById('prop').onpointerup = () => hits.prop++;
  document.getElementById('ign').addEventListener('click', () => hits.ign = 1);
  document.body.addEventListener('click', () => hits.body++);
</script>"""


def centre_of(p, selector):
    return tuple(p.js("""(s) => { const r = document.querySelector(s).getBoundingClientRect();
        return [(r.left + r.width / 2) / innerWidth, (r.top + r.height / 2) / innerHeight]; }""",
                      selector))


def test_listener_detection_makes_plain_elements_dwell_clickable(open_page, sender, tmp_path):
    p = open_page(url=page_file(tmp_path, "listeners.html", LISTENER_BODY), dwellMs=300)
    inspect = {sel: p.js(f"(() => {{ const r = HandAdapter.inspect(document.querySelector('{sel}'));"
                         " return [r.clickable, r.reason]; })()")
               for sel in ["#pd", "#grab", "#tn", "#inline", "#prop", "#none", "#ign"]}
    assert inspect == {
        "#pd": [True, "listener"], "#grab": [False, "drag-only (cursor grab)"],
        "#tn": [False, "drag-like listener"], "#inline": [True, "listener"],
        "#prop": [True, "listener"], "#none": [False, "not clickable"],
        "#ign": [False, "data-hand-ignore"]}
    for hand, sel in enumerate(["#pd", "#grab", "#tn", "#inline", "#prop", "#none", "#ign"], 1):
        sender.set_hands({hand: centre_of(p, sel)})
        time.sleep(0.8)
        sender.set_hands({})
        time.sleep(0.6)
    hits = p.js("window.hits")
    assert (hits["pd"], hits["inline"], hits["prop"]) == (1, 1, 1)
    assert (hits["grab"], hits["tn"]) == (0, 0)          # never clicks drag-only elements
    assert "ign" not in hits
    assert hits["body"] == 3                             # the three clicks, nothing more


def test_listener_detection_can_be_turned_off(open_page, sender, tmp_path):
    p = open_page(url=page_file(tmp_path, "listeners.html", LISTENER_BODY), dwellMs=300,
                  detectListeners=False)
    assert p.js("HandAdapter.inspect(document.querySelector('#pd')).clickable") is False
    sender.set_hands({1: centre_of(p, "#pd")})
    time.sleep(0.9)
    assert p.js("window.hits.pd") == 0


def test_listeners_removed_again_no_longer_count(open_page, sender, tmp_path):
    body = """<div id=x class=t style="left:20px;top:20px">x</div><script>
      const f = () => {}; const x = document.getElementById('x');
      x.addEventListener('click', f); x.removeEventListener('click', f);</script>"""
    p = open_page(url=page_file(tmp_path, "removed.html", body))
    assert p.js("HandAdapter.inspect(document.querySelector('#x')).clickable") is False
