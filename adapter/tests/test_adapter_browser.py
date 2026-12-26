"""Browser tests for adapter/hand-adapter.js with adapter/demo.html.

Headless Chromium (Playwright) loads demo.html from a file:// URL; a scripted
WebSocket sender (adapter/dev_server.py, messages built with messages.py)
plays the hands. Skipped when Playwright is not installed:

    pip install -r adapter/requirements-test.txt
    python -m playwright install chromium
    python -m pytest adapter/tests -v

These tests run in real time (the adapter works on animation frames and
timers), so they wait with time.sleep.
"""

import json
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from browser_helpers import EMPTY, HEIGHT, SCRIPT_URL, WIDTH, glide  # noqa: E402


# --- connection and mapping ------------------------------------------------------

def test_connects_and_shows_the_dot_at_the_mapped_position(open_page, sender):
    p = open_page()
    sender.set_hands({1: (0.25, 0.5)})
    p.wait("HandAdapter.hands.length === 1")
    hand = p.js("HandAdapter.hands[0]")
    assert (hand["id"], hand["screenX"], hand["screenY"], hand["active"]) == (1, 250, 350, True)
    p.wait("(() => { const d = document.querySelector('[data-hand-adapter]').shadowRoot"
           ".querySelector('.dot[data-hand=\"1\"]'); if (!d) return false;"
           " const r = d.getBoundingClientRect();"
           " return Math.abs(r.left + r.width / 2 - 250) < 1 && Math.abs(r.top + r.height / 2 - 350) < 1; })()")
    assert p.js("getComputedStyle(document.querySelector('[data-hand-adapter]')).pointerEvents") == "none"
    assert p.js("document.querySelector('[data-hand-adapter]').shadowRoot.querySelector('.badge').hidden")


def test_mirror_x(open_page, sender):
    p = open_page(mirrorX=True)
    sender.set_hands({1: (0.25, 0.5)})
    p.wait("HandAdapter.hands.length === 1")
    assert p.js("HandAdapter.hands[0].screenX") == 750


def test_set_transform_hook(open_page, sender):
    p = open_page()
    p.js("HandAdapter.setTransform(({x, y}) => ({x: x / 2, y: y / 2 + 0.5}))")
    sender.set_hands({1: (0.5, 0.5)})
    p.wait("HandAdapter.hands.length === 1")
    assert (p.js("HandAdapter.hands[0].screenX"), p.js("HandAdapter.hands[0].screenY")) == (250, 525)


def test_coordinates_are_clamped(open_page, sender):
    p = open_page()
    sender.frames(False)
    for _ in range(10):
        sender.raw(json.dumps({"type": "frame", "version": 1, "timestamp_ms": 1,
                               "hands": [{"id": 4, "x": 1.4, "y": -0.3, "confidence": 0.9}]}))
        time.sleep(0.03)
    p.wait("HandAdapter.hands.length === 1")
    assert (p.js("HandAdapter.hands[0].x"), p.js("HandAdapter.hands[0].y")) == (1, 0)
    assert (p.js("HandAdapter.hands[0].screenX"), p.js("HandAdapter.hands[0].screenY")) == (WIDTH, 0)


def test_invalid_messages_are_ignored_without_errors(open_page, sender):
    p = open_page()
    sender.frames(False)
    target = p.center("#btn1")
    for text in ["not json", "[1, 2", json.dumps({"type": "hello", "version": 1}),
                 json.dumps({"type": "frame", "version": 2, "timestamp_ms": 5,
                             "hands": [{"id": 1, "x": target[0], "y": target[1], "confidence": 1}]}),
                 json.dumps({"type": "event", "version": 1, "timestamp_ms": 6, "name": "wave",
                             "hand_id": 1, "x": 0.5, "y": 0.5}),
                 json.dumps({"type": "event", "version": 1, "timestamp_ms": 7, "name": "wave",
                             "hand_id": 1, "x": 0.5, "y": 0.5}),
                 json.dumps({"type": "frame", "version": 1, "timestamp_ms": 8, "hands": "x"}),
                 json.dumps({"type": "frame", "version": 1, "timestamp_ms": 9,
                             "hands": [{"id": "a", "x": 0.5, "y": 0.5}]})]:
        sender.raw(text)
    time.sleep(0.4)
    assert p.js("HandAdapter.hands.length") == 0                 # version 2 frame was ignored
    assert sum("unknown event name \"wave\"" in w for w in p.warnings) == 1   # logged once
    assert any("not valid JSON" in w for w in p.warnings)
    assert any("version 2" in w for w in p.warnings)
    sender.frames(True)                                          # still works afterwards
    sender.set_hands({1: target})
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=3)


# --- dwell -------------------------------------------------------------------------

def test_dwell_gives_exactly_one_click_after_dwell_ms(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn1")})
    time.sleep(0.5)
    assert p.count("#btn1") == 0                                  # 700 ms not reached yet
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=1.0)
    time.sleep(1.5)
    assert p.count("#btn1") == 1                                  # no second click while staying
    assert p.types() == ["pointerover", "pointerenter", "pointerenter", "pointerenter",
                         "pointerdown", "pointerup", "pointerout",
                         "pointerleave", "pointerleave", "pointerleave", "click"]
    enters = [e["target"] for e in p.events("pointerenter", 101)]
    leaves = [e["target"] for e in p.events("pointerleave", 101)]
    assert enters == ["html", "body", "#btn1"] and leaves == ["#btn1", "body", "html"]
    click = p.events("click", 101)[0]
    assert (click["target"], click["pointerType"], click["trusted"], click["detail"]) == \
        ("#btn1", "touch", False, 1)
    down = p.events("pointerdown", 101)[0]
    assert (down["buttons"], down["primary"]) == (1, True)
    assert p.events("mousedown") == [] and p.events("mouseup") == []   # no compatibility events


def test_leaving_before_dwell_ms_cancels(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn1")})
    time.sleep(0.45)
    sender.set_hands({1: EMPTY})
    time.sleep(1.0)
    assert p.count("#btn1") == 0
    assert p.events(pointer_id=101) == []


def test_short_leave_within_grace_keeps_the_dwell(open_page, sender):
    p = open_page()
    on, off = p.center("#btn1"), EMPTY
    sender.set_hands({1: on})
    time.sleep(0.35)
    sender.set_hands({1: off})
    time.sleep(0.07)                                              # < dwellLeaveGraceMs 150
    sender.set_hands({1: on})
    time.sleep(0.5)                                               # 0.92 s since the start
    assert p.count("#btn1") == 1


def test_no_second_click_until_the_hand_has_left(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn1")})
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=1.5)
    sender.set_hands({1: EMPTY})
    time.sleep(0.4)                                               # away > 250 ms: re-armed
    sender.set_hands({1: p.center("#btn1")})
    p.wait("document.querySelector('#btn1 .count').textContent === '2'", timeout=1.5)


def test_moving_to_another_button_restarts_the_dwell(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn1")})
    time.sleep(0.5)
    sender.set_hands({1: p.center("#btn2")})
    time.sleep(0.5)
    assert (p.count("#btn1"), p.count("#btn2")) == (0, 0)
    p.wait("document.querySelector('#btn2 .count').textContent === '1'", timeout=1.0)
    assert p.count("#btn1") == 0


def test_ring_shows_dwell_progress(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn2")})
    p.wait("(() => { const d = document.querySelector('[data-hand-adapter]').shadowRoot"
           ".querySelector('.dot'); return d && Number(d.dataset.progress) > 0.3; })()", timeout=1)


@pytest.mark.parametrize("selector", ["#plain", "#box1"])
def test_non_clickable_and_drag_only_elements_are_not_clicked(open_page, sender, selector):
    p = open_page()
    sender.set_hands({1: p.center(selector)})
    time.sleep(1.5)
    assert p.events(pointer_id=101) == []
    if selector == "#plain":
        assert p.count("#plain") == 0


def test_data_hand_ignore_and_data_hand_dwell(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#ignored")})
    time.sleep(1.2)
    assert p.count("#ignored") == 0
    sender.set_hands({1: p.center("#fast")})
    time.sleep(0.45)                                              # 200 ms dwell, not 700
    assert p.count("#fast") == 1


def test_iframe_button_is_clicked(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#inner")})
    p.wait("demoEvents.some(e => e.type === 'frameclick')", timeout=2)
    assert p.events("frameclick")[0]["pointerId"] == 101
    assert p.js("document.getElementById('frame').contentDocument"
                ".querySelector('#inner span').textContent") == "1"


# --- select mode ---------------------------------------------------------------------

def test_select_mode_clicks_on_a_select_event_only(open_page, sender):
    p = open_page(tap="select")
    target = p.center("#btn2")
    sender.set_hands({1: target})
    time.sleep(1.2)
    assert p.count("#btn2") == 0                                  # no dwell in select mode
    sender.event("hold_start", 1, *target)
    p.wait("(() => { const d = document.querySelector('[data-hand-adapter]').shadowRoot"
           ".querySelector('.dot'); return d && d.dataset.progress !== undefined; })()", timeout=1)
    sender.event("select", 1, *target)
    p.wait("document.querySelector('#btn2 .count').textContent === '1'", timeout=1)
    time.sleep(0.3)
    assert p.count("#btn2") == 1


# --- grab and release ------------------------------------------------------------------

def test_grab_move_release_drags_box_1_into_the_drop_zone(open_page, sender):
    p = open_page(tap="select")
    start, end = p.center("#box1"), p.center("#drop")
    sender.set_hands({1: start})
    time.sleep(0.2)
    sender.event("grab", 1, *start)
    glide(sender, 1, start, end)
    sender.event("release", 1, *end)
    p.wait("document.getElementById('box1').dataset.dropped === 'true'", timeout=2)
    types = p.types()
    assert p.events("pointerdown", 101)[0]["target"] == "#box1"
    assert types.index("pointerdown") < types.index("gotpointercapture") < types.index("pointerup")
    assert "gotpointercapture" in types and "lostpointercapture" in types
    assert p.events("click", 101) == []                           # moved more than clickSlopPx
    assert len(p.events("pointermove", 101)) > 5


def test_element_level_capture_box_2_works(open_page, sender):
    p = open_page(tap="select")
    start, end = p.center("#box2"), p.center("#drop")
    sender.set_hands({1: start})
    time.sleep(0.2)
    sender.event("grab", 1, *start)
    glide(sender, 1, start, end)
    sender.event("release", 1, *end)
    p.wait("document.getElementById('box2').dataset.dropped === 'true'", timeout=2)
    moves = p.events("pointermove", 101)
    assert moves and all(m["target"] == "#box2" for m in moves)  # captured


def test_small_movement_between_grab_and_release_gives_a_click(open_page, sender):
    p = open_page(tap="select")
    x, y = p.center("#btn3")
    sender.set_hands({1: (x, y)})
    time.sleep(0.2)
    sender.event("grab", 1, x, y)
    glide(sender, 1, (x, y), (x + 10 / WIDTH, y), seconds=0.2, steps=5)
    sender.event("release", 1, x + 10 / WIDTH, y)
    p.wait("document.querySelector('#btn3 .count').textContent === '1'", timeout=1)


def test_grab_twice_and_release_without_grab_are_ignored(open_page, sender):
    p = open_page(tap="select")
    x, y = p.center("#btn3")
    sender.set_hands({1: (x, y)})
    time.sleep(0.2)
    sender.event("release", 1, x, y)                              # no grab: nothing
    sender.event("grab", 1, x, y)
    sender.event("grab", 1, x, y)                                 # already pressed: nothing
    time.sleep(0.1)
    sender.event("release", 1, x, y)
    p.wait("document.querySelector('#btn3 .count').textContent === '1'", timeout=1)
    assert len(p.events("pointerdown", 101)) == 1 and len(p.events("pointerup", 101)) == 1


def test_hand_lost_during_a_drag_gives_pointercancel(open_page, sender):
    p = open_page(tap="select")
    start = p.center("#box1")
    sender.set_hands({1: start})
    time.sleep(0.2)
    sender.event("grab", 1, *start)
    glide(sender, 1, start, (start[0] + 0.1, start[1]), seconds=0.3, steps=6)
    sender.set_hands({})
    time.sleep(0.3)
    assert p.events("pointercancel", 101) == []                   # within lostGraceMs
    p.wait("demoEvents.some(e => e.type === 'pointercancel' && e.pointerId === 101)", timeout=1)
    types = p.types()
    assert types[types.index("pointercancel"):][:3] == ["pointercancel", "lostpointercapture",
                                                        "pointerout"]
    assert p.js("document.getElementById('box1').dataset.dropped") is None
    p.wait("HandAdapter.hands.length === 0")


def test_corner_press_opens_the_panel_unless_blocked(open_page, sender):
    p = open_page(tap="select")
    corner = p.center("#corner")
    sender.set_hands({1: corner})
    time.sleep(0.2)
    sender.event("grab", 1, *corner)
    time.sleep(1.7)
    assert p.js("document.getElementById('panel').hidden") is False
    sender.event("release", 1, *corner)


def test_blocked_zones(open_page, sender):
    p = open_page(blockedZones=[{"x": 0.9, "y": 0, "w": 0.1, "h": 0.15},
                                {"x": 0, "y": 0.05, "w": 0.16, "h": 0.15}])
    sender.set_hands({1: p.center("#btn1")})                     # inside the 2nd zone
    time.sleep(1.2)
    assert p.count("#btn1") == 0 and p.events(pointer_id=101) == []
    corner = p.center("#corner")
    sender.set_hands({1: corner})
    sender.event("grab", 1, *corner)                              # grab in a zone: nothing
    time.sleep(1.7)
    assert p.js("document.getElementById('panel').hidden") is True
    sender.event("release", 1, *corner)
    # a drag that moves into a zone is cancelled
    p.js("HandAdapter.configure({tap: 'select'})")
    start = p.center("#box1")
    sender.set_hands({1: start})
    time.sleep(0.6)
    sender.event("grab", 1, *start)
    glide(sender, 1, start, p.center("#btn1"), seconds=0.6)
    p.wait("demoEvents.some(e => e.type === 'pointercancel' && e.pointerId === 101)", timeout=1)


# --- several hands ------------------------------------------------------------------------

def test_mode_first_only_the_first_hand_controls_then_hands_over(open_page, sender):
    p = open_page()
    sender.set_hands({1: EMPTY})
    time.sleep(0.2)
    btn = p.center("#btn2")
    sender.set_hands({1: EMPTY, 2: btn})
    time.sleep(1.2)
    assert p.count("#btn2") == 0                                  # hand 2 is ignored
    assert p.js("HandAdapter.hands.map(h => [h.id, h.active])") == [[1, True], [2, False]]
    assert p.js("document.querySelector('[data-hand-adapter]').shadowRoot"
                ".querySelector('.dot[data-hand=\"2\"]').classList.contains('ignored')")
    sender.set_hands({2: btn})                                    # hand 1 leaves
    time.sleep(0.3)
    assert p.count("#btn2") == 0                                  # within lostGraceMs
    p.wait("document.querySelector('#btn2 .count').textContent === '1'", timeout=1.5)
    assert p.events("click", 102) and not p.events(pointer_id=101)


def test_mode_first_ignores_grab_from_other_hands(open_page, sender):
    p = open_page(tap="select")
    sender.set_hands({1: EMPTY})
    time.sleep(0.2)
    box = p.center("#box1")
    sender.set_hands({1: EMPTY, 2: box})
    time.sleep(0.2)
    sender.event("grab", 2, *box)
    time.sleep(0.3)
    assert p.events(pointer_id=102) == []


def test_mode_all_two_simultaneous_drags(open_page, sender):
    p = open_page(mode="all", tap="select")
    b1, b2 = p.center("#box1"), p.center("#box2")
    drop = p.center("#drop")
    d1, d2 = (drop[0] - 0.04, drop[1]), (drop[0] + 0.04, drop[1])
    sender.set_hands({1: b1, 2: b2})
    time.sleep(0.2)
    sender.event("grab", 1, *b1)
    sender.event("grab", 2, *b2)
    for i in range(1, 21):
        f = i / 20
        sender.set_hands({1: (b1[0] + (d1[0] - b1[0]) * f, b1[1] + (d1[1] - b1[1]) * f),
                          2: (b2[0] + (d2[0] - b2[0]) * f, b2[1] + (d2[1] - b2[1]) * f)})
        time.sleep(0.03)
    sender.event("release", 1, *d1)
    sender.event("release", 2, *d2)
    p.wait("document.getElementById('box1').dataset.dropped === 'true' && "
           "document.getElementById('box2').dataset.dropped === 'true'", timeout=2)
    downs = p.events("pointerdown")
    assert sorted(d["pointerId"] for d in downs) == [101, 102]
    assert {d["pointerId"]: d["primary"] for d in downs} == {101: True, 102: False}
    assert {m["pointerId"] for m in p.events("pointermove")} == {101, 102}


# --- tracker silent, reconnect ---------------------------------------------------------------

def test_stale_tracker_cancels_and_shows_the_badge(open_page, sender):
    p = open_page(tap="select")
    start = p.center("#box1")
    sender.set_hands({1: start})
    time.sleep(0.2)
    sender.event("grab", 1, *start)
    time.sleep(0.2)
    sender.frames(False)
    p.wait("HandAdapter.status === 'silent'", timeout=2)
    assert p.events("pointercancel", 101)
    badge = "document.querySelector('[data-hand-adapter]').shadowRoot.querySelector('.badge')"
    assert p.js(f"{badge}.hidden") is False
    assert "tracker silent" in p.js(f"{badge}.textContent")
    assert p.js("HandAdapter.hands.length") == 0
    sender.frames(True)
    p.wait("HandAdapter.status === 'connected'")
    p.wait(f"{badge}.hidden === true")


def test_reconnects_after_the_sender_restarts(open_page, sender):
    p = open_page(allowed_errors=("WebSocket connection to",))
    # "; null": page.evaluate would call a returned function (on() returns one)
    p.js("HandAdapter.on('status', s => (window.statuses = window.statuses || []).push(s)); null")
    sender.stop()
    p.wait("HandAdapter.status === 'reconnecting'")
    badge = "document.querySelector('[data-hand-adapter]').shadowRoot.querySelector('.badge')"
    assert "reconnecting" in p.js(f"{badge}.textContent") and p.js(f"{badge}.hidden") is False
    time.sleep(1.0)
    sender.start()                                               # same port
    p.wait("HandAdapter.status === 'connected'", timeout=8)
    sender.set_hands({1: p.center("#btn1")})
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=2)
    statuses = p.js("window.statuses")
    assert statuses[0] == "reconnecting" and statuses[-1] == "connected"


# --- start overlay ------------------------------------------------------------------------------

def test_start_overlay_blocks_events_until_a_real_click(open_page, sender):
    p = open_page(requireStart=True)
    p.js("window.bubbledClicks = 0; document.addEventListener('click', () => bubbledClicks++)")
    sender.set_hands({1: p.center("#btn1")})
    time.sleep(1.2)
    assert p.events(pointer_id=101) == [] and p.count("#btn1") == 0
    root = "document.querySelector('[data-hand-adapter]').shadowRoot"
    assert "Click or press a key to start" in p.js(f"{root}.querySelector('.veil').textContent")
    x, y = p.center("#btn3")
    p.page.mouse.click(x * WIDTH, y * HEIGHT)                    # a real (trusted) click
    p.wait(f"{root}.querySelector('.veil') === null", timeout=1)
    assert p.count("#btn3") == 0 and p.js("bubbledClicks") == 0  # the page never got it
    sender.set_hands({1: EMPTY})
    time.sleep(0.3)
    sender.set_hands({1: p.center("#btn1")})
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=1.5)


def test_start_overlay_a_key_also_starts(open_page, sender):
    p = open_page(requireStart=True)
    p.page.keyboard.press("Space")
    root = "document.querySelector('[data-hand-adapter]').shadowRoot"
    p.wait(f"{root}.querySelector('.veil') === null", timeout=1)
    sender.set_hands({1: p.center("#btn1")})
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=1.5)


# --- API, config, stop ----------------------------------------------------------------------------

def test_stop_leaves_nothing_behind(open_page, sender):
    p = open_page()
    sender.set_hands({1: p.center("#btn1")})
    p.wait("HandAdapter.hands.length === 1")
    p.js("HandAdapter.stop(); HandAdapter.stop();")              # twice is fine
    assert p.js("document.querySelector('[data-hand-adapter]')") is None
    assert p.js("Element.prototype.setPointerCapture.toString().includes('[native code]')")
    assert p.js("Element.prototype.hasPointerCapture.toString().includes('[native code]')")
    assert p.js("document.getElementById('frame').contentWindow.Element.prototype"
                ".setPointerCapture.toString().includes('[native code]')")
    assert p.js("HandAdapter.status") == "stopped"
    time.sleep(0.3)
    assert sender.client_count == 0
    time.sleep(1.0)
    assert p.count("#btn1") == 0 and p.events(pointer_id=101) == []
    p.js("HandAdapter.start()")                                  # and it can start again
    p.wait("HandAdapter.status === 'connected'")
    p.wait("document.querySelector('#btn1 .count').textContent === '1'", timeout=2)


def test_pointer_capture_patch_passes_other_ids_to_the_browser(open_page, sender):
    p = open_page()
    result = p.js("""() => {
        try { document.getElementById('box1').setPointerCapture(7); return 'no error'; }
        catch (e) { return e.name; }
    }""")
    assert result == "NotFoundError"                             # the browser's own behaviour
    assert p.js("document.getElementById('box1').hasPointerCapture(101)") is False


def test_loaded_twice_does_nothing_the_second_time(open_page, sender):
    p = open_page()
    p.page.add_script_tag(url=SCRIPT_URL)
    time.sleep(0.2)
    assert any("loaded twice" in w for w in p.warnings)
    assert p.js("document.querySelectorAll('[data-hand-adapter]').length") == 1


def test_configure_validates_and_reports(open_page, sender):
    p = open_page()
    p.js("HandAdapter.configure({dwellMs: -5, mode: 'many', colour: 'red', clickSlopPx: 30})")
    cfg = p.js("HandAdapter.config")
    assert (cfg["dwellMs"], cfg["mode"], cfg["clickSlopPx"]) == (700, "first", 30)
    assert sum("dwellMs" in w or "mode" in w or "colour" in w for w in p.warnings) == 3


def test_data_attributes_configure_the_adapter(browser, sender, tmp_path):
    page_file = tmp_path / "game.html"
    page_file.write_text(
        f'<!DOCTYPE html><html><body><button id="b" style="cursor:pointer">b</button>'
        f'<script src="{SCRIPT_URL}" data-url="ws://127.0.0.1:{sender.port}" data-mode="all" '
        f'data-dwell-ms="300" data-require-start="false" data-mirror-x="" '
        f'data-blocked-zones=\'[{{"x":0,"y":0,"w":0.1,"h":0.1}}]\' data-tap-press-ms="oops">'
        f'</script></body></html>', encoding="utf-8")
    context = browser.new_context()
    page = context.new_page()
    warnings, errors = [], []
    page.on("console", lambda m: (warnings if m.type == "warning" else errors).append(m.text)
            if m.type in ("warning", "error") else None)
    page.goto(page_file.as_uri())
    cfg = page.evaluate("HandAdapter.config")
    assert (cfg["mode"], cfg["dwellMs"], cfg["requireStart"], cfg["mirrorX"]) == ("all", 300, False, True)
    assert cfg["blockedZones"] == [{"x": 0, "y": 0, "w": 0.1, "h": 0.1}] and cfg["tapPressMs"] == 50
    assert any("tapPressMs" in w for w in warnings)
    page.wait_for_function("HandAdapter.status === 'connected'")
    context.close()
    assert errors == []


def test_on_hands_event_and_status_callbacks(open_page, sender):
    p = open_page()
    p.js("""window.got = {hands: 0, events: []};
            HandAdapter.on('hands', hs => { if (hs.length) got.hands++; });
            HandAdapter.on('event', e => got.events.push(e.name + ':' + e.handId)); null""")
    sender.set_hands({1: EMPTY})
    sender.event("hold_start", 1, *EMPTY)
    sender.event("hold_cancel", 1, *EMPTY)
    p.wait("got.hands > 3 && got.events.length === 2")
    assert p.js("got.events") == ["hold_start:1", "hold_cancel:1"]
    assert p.js("typeof HandAdapter.on('nope', () => {})") == "function"


def test_movement_mode_requires_motion_and_locks_one_hand(open_page, sender):
    p = open_page(mode="movement", tap="select", lostGraceMs=150)
    active = "HandAdapter.hands.filter(h => h.active).map(h => h.id).join()"
    sender.set_hands({1: (0.2, 0.2), 2: (0.4, 0.4)})
    p.wait("HandAdapter.hands.length === 2")
    assert p.js(active) == ""
    sender.set_hands({1: (0.21, 0.2), 2: (0.65, 0.4)})
    p.wait(active + " === '2'")
    sender.set_hands({1: (0.5, 0.2), 2: (0.65, 0.4)})
    p.wait("HandAdapter.hands.some(h => h.id === 1 && h.screenX === 500)")
    assert p.js(active) == "2"
    sender.set_hands({1: (0.5, 0.2)})
    p.wait("HandAdapter.hands.length === 1")
    assert p.js(active) == ""
    sender.set_hands({1: (0.7, 0.2)})
    p.wait(active + " === '1'")


def test_desk_targets_require_owner_and_count_each_hit_once(open_page, sender):
    from browser_helpers import ADAPTER
    p = open_page(url=(ADAPTER / "desk.html").as_uri())
    sender.set_hands({1: (0.15, 0.2), 2: (0.3, 0.5)})
    p.wait("HandAdapter.hands.length === 2")
    sender.event("select", 1, 0.15, 0.2)
    sender.set_hands({1: (0.15, 0.2), 2: (0.5, 0.5)})
    p.wait("HandAdapter.hands.some(h => h.id === 2 && h.active)")
    for _ in range(2):
        sender.event("select", 2, 0.5, 0.5)
        time.sleep(0.2)
    assert p.js("document.querySelector('output').value") == "1 / 9"
    assert p.js("document.querySelectorAll('button')[4].classList.contains('done')")
    p.page.keyboard.press("r")
    assert p.js("document.querySelector('output').value") == "0 / 9"
