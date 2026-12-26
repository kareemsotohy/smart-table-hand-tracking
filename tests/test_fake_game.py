"""fake_game.py: the message validator, the command line, and the fake tracker's scene."""

import io
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

import fake_game
from fake_game import MessageValidator, describe
from publisher import Publisher

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fake_tracker  # noqa: E402


def sample_text(name):
    return (ROOT / "contracts" / name).read_text(encoding="utf-8")


def frame(t, *hands, **extra):
    msg = {"type": "frame", "version": 1, "timestamp_ms": t,
           "hands": [{"id": i, "x": x, "y": y, "confidence": 0.9} for i, x, y in hands]}
    msg.update(extra)
    return json.dumps(msg)


def event(t, hand_id=1, x=0.5, y=0.5, **extra):
    msg = {"type": "event", "version": 1, "timestamp_ms": t, "name": "select",
           "hand_id": hand_id, "x": x, "y": y}
    msg.update(extra)
    return json.dumps(msg)


def problems_of(*texts):
    """Problems reported for the last message after feeding all of them."""
    v = MessageValidator()
    for text in texts[:-1]:
        assert v.check(text)[1] == [], text
    return v.check(texts[-1])[1]


def without(text, key, inside_hand=False):
    msg = json.loads(text)
    if inside_hand:
        del msg["hands"][0][key]
    else:
        del msg[key]
    return json.dumps(msg)


# --- the validator accepts the contract ------------------------------------

@pytest.mark.parametrize("name", ["frame.sample.json", "frame_empty.sample.json",
                                  "event.sample.json", "event_hold_start.sample.json",
                                  "event_hold_cancel.sample.json", "event_grab.sample.json",
                                  "event_release.sample.json"])
def test_accepts_the_contract_samples(name):
    # Each on its own: the samples' timestamps are examples, not one sequence.
    assert MessageValidator().check(sample_text(name))[1] == []


def test_accepts_same_timestamp_and_a_hand_that_stays():
    assert problems_of(frame(10, (1, 0.5, 0.5)), event(10), frame(10, (1, 0.6, 0.5))) == []


def test_accepts_unknown_event_names_and_extra_fields():
    assert problems_of(event(1, name="drag", extra=True)) == []


def test_accepts_a_whole_hold_sequence():
    # A frame every 100 ms (a real tracker sends one per image), events in between.
    texts = []
    for t in range(0, 1100, 100):
        texts += [event(t, name="hold_start")] if t == 200 else []
        texts += [event(t, name="select")] if t == 1000 else []
        texts.append(frame(t, (1, 0.5, 0.5)))
    texts += [event(1500, name="hold_start"), event(1800, name="hold_cancel")]
    assert problems_of(*texts) == []


@pytest.mark.parametrize("name", ["hold_start", "hold_cancel"])
def test_new_event_names_need_the_same_fields(name):
    assert any("missing field(s): hand_id" in p
               for p in problems_of(without(event(0, name=name), "hand_id")))
    assert any("x must be a number from 0 to 1" in p for p in problems_of(event(0, name=name, x=3)))


@pytest.mark.parametrize("name", ["grab", "release"])
def test_grab_and_release_are_known_event_names(name):
    msg = json.loads(sample_text(f"event_{name}.sample.json"))
    assert MessageValidator().check(json.dumps(msg))[1] == []
    assert "unknown" not in describe(msg)
    assert describe(msg).startswith(f"EVENT  t= {msg['timestamp_ms']} ms  {name} by hand #2")


def test_a_drag_sequence_is_valid():
    texts = [frame(0, (2, 0.30, 0.55)), event(100, name="grab", hand_id=2, x=0.30, y=0.55),
             frame(100, (2, 0.30, 0.55)), frame(200, (2, 0.50, 0.50)),
             event(300, name="release", hand_id=2, x=0.62, y=0.48), frame(300, (2, 0.62, 0.48))]
    assert problems_of(*texts) == []


def test_known_event_names_match_messages_py():
    import messages
    assert set(fake_game.KNOWN_EVENT_NAMES) == set(messages.EVENT_NAMES)


def test_accepts_edges_0_and_1():
    assert problems_of(frame(1, (1, 0, 1)), event(2, x=1, y=0)) == []


# --- the validator rejects each kind of violation --------------------------

@pytest.mark.parametrize("text, expected", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "not a JSON object"),
    ('{"type": "hello", "version": 1, "timestamp_ms": 0}', "type must be 'frame' or 'event'"),
    ('{"version": 1, "timestamp_ms": 0, "hands": []}', "type must be"),
    (frame(0, version=2), "version must be 1"),
    (frame(0, version="1"), "version must be 1"),
    (without(frame(0), "version"), "missing field(s): version"),
    (without(frame(0), "hands"), "missing field(s): hands"),
    (without(frame(0), "timestamp_ms"), "missing field(s): timestamp_ms"),
    (without(event(0), "hand_id"), "missing field(s): hand_id"),
    (without(event(0), "name"), "missing field(s): name"),
    (without(frame(0, (1, 0.5, 0.5)), "confidence", inside_hand=True), "missing field(s): confidence"),
    (frame(0, hands="none"), "hands must be a list"),
    (frame(0, (1, 1.2, 0.5)), "x must be a number from 0 to 1"),
    (frame(0, (1, 0.5, -0.1)), "y must be a number from 0 to 1"),
    (frame(0, (1, "0.5", 0.5)), "x must be a number from 0 to 1"),
    (event(0, x=2), "x must be a number from 0 to 1"),
    (event(0, y=None), "y must be a number from 0 to 1"),
    (frame(-5), "timestamp_ms must be a whole number"),
    (frame(1.5), "timestamp_ms must be a whole number"),
    (frame(0, (1.0, 0.5, 0.5)), "id must be a whole number"),
    (event(0, hand_id="1"), "hand_id must be a whole number"),
    (frame(0, (1, 0.5, 0.5), (1, 0.6, 0.6)), "the same hand id appears twice"),
])
def test_rejects(text, expected):
    problems = problems_of(text)
    assert any(expected in p for p in problems), problems


def test_rejects_timestamp_going_back():
    problems = problems_of(frame(100), event(90))
    assert any("timestamp_ms went back from 100 to 90" in p for p in problems)


def test_rejects_hand_id_reused_after_it_disappeared():
    texts = [frame(1, (1, 0.5, 0.5)), frame(2), frame(302, (1, 0.5, 0.5))]
    assert any("[1] reused after the hand was gone for more than 300 ms" in p
               for p in problems_of(*texts))


def test_rejects_hand_id_reused_after_other_hands_replaced_it():
    texts = [frame(1, (1, 0.5, 0.5)), frame(200, (2, 0.5, 0.5)),
             frame(400, (2, 0.5, 0.5), (1, 0.1, 0.1))]
    assert any("[1] reused" in p for p in problems_of(*texts))


def test_hand_briefly_missing_may_come_back_with_its_id():
    # The tracker keeps an id for 300 ms; frames leave the hand out meanwhile.
    texts = [frame(0, (1, 0.5, 0.5)), frame(33), frame(66), frame(300, (1, 0.5, 0.5)),
             frame(333), frame(600, (1, 0.5, 0.5))]
    assert problems_of(*texts) == []


def test_describe_is_one_compact_line():
    msg = json.loads(sample_text("frame.sample.json"))
    assert describe(msg) == "frame  t= 152340 ms  #1 (0.42,0.63)  #3 (0.77,0.18)"
    assert "no hands" in describe(json.loads(sample_text("frame_empty.sample.json")))
    assert describe(json.loads(sample_text("event.sample.json"))) == \
        "EVENT  t= 153400 ms  select by hand #1 at (0.42,0.63)"
    assert describe(json.loads(sample_text("event_hold_start.sample.json"))) == \
        "EVENT  t= 152600 ms  hold_start by hand #1 at (0.42,0.63)"
    assert describe(json.loads(sample_text("event_hold_cancel.sample.json"))) == \
        "EVENT  t= 154950 ms  hold_cancel by hand #3 at (0.77,0.18)"
    assert describe(json.loads(event(1, name="drag"))).endswith(
        "(unknown event name, a game ignores it)")


# --- command line ------------------------------------------------------------

def publish_in_background(pub, stop, hands=((1, 0.5, 0.5, 0.9),)):
    def run():
        t = 0
        while not stop.is_set():
            pub.publish_frame(t, list(hands))
            t += 10
            time.sleep(0.005)
    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_count_exits_0_when_all_valid():
    stop = threading.Event()
    with Publisher("127.0.0.1", 0, log=lambda _: None) as pub:
        thread = publish_in_background(pub, stop)
        out = io.StringIO()
        code = fake_game.main(["--url", f"ws://127.0.0.1:{pub.port}", "--count", "20"], out=out)
        stop.set()
        thread.join()
    lines = out.getvalue().splitlines()
    assert code == 0
    assert sum(line.startswith("frame") for line in lines) == 20
    assert "Received 20 messages (20 frames, 0 events), 0 invalid." in lines


def test_quiet_prints_only_violations_and_count_exits_1():
    with Publisher("127.0.0.1", 0, log=lambda _: None) as pub:
        def send_bad():
            time.sleep(0.3)
            pub._call(pub._queue_frame, frame(5, (1, 0.5, 0.5)))
            time.sleep(0.05)
            pub._call(pub._queue_frame, frame(3, (1, 1.5, 0.5)))    # back in time, x > 1
        threading.Thread(target=send_bad).start()
        out = io.StringIO()
        code = fake_game.main(["--url", f"ws://127.0.0.1:{pub.port}", "--count", "2",
                               "--quiet"], out=out)
    text = out.getvalue()
    assert code == 1
    assert "!! INVALID message 2" in text
    assert "went back from 5 to 3" in text and "x must be a number from 0 to 1" in text
    assert "frame  t=" not in text                  # quiet: valid messages not printed
    assert "1 invalid" in text


def test_server_not_running_retries_then_clear_message(monkeypatch, capsys):
    monkeypatch.setattr(fake_game, "RETRY_DELAY", 0.01)
    monkeypatch.setattr(fake_game, "CONNECT_TRIES", 3)
    with socket.socket() as s:                       # a port with nothing listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    out = io.StringIO()
    code = fake_game.main(["--url", f"ws://127.0.0.1:{port}", "--count", "1"], out=out)
    assert code == 1
    assert out.getvalue().count("Cannot connect") == 3
    assert "Gave up: no tracker at" in capsys.readouterr().err


def test_server_stops_before_count_reached():
    stop = threading.Event()
    pub = Publisher("127.0.0.1", 0, log=lambda _: None).start()
    thread = publish_in_background(pub, stop)
    threading.Timer(0.5, lambda: (stop.set(), pub.stop())).start()
    out = io.StringIO()
    code = fake_game.main(["--url", f"ws://127.0.0.1:{pub.port}", "--count", "100000",
                           "--quiet"], out=out)
    thread.join()
    assert code == 1
    assert "server closed the connection (code 1001)" in out.getvalue()


def test_default_url_comes_from_config(tmp_path):
    config = (ROOT / "config.yaml").read_text(encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        config.replace("port: 8765", "port: 9001").replace("host: 127.0.0.1", "host: 0.0.0.0"),
        encoding="utf-8")
    assert fake_game.default_url(tmp_path / "config.yaml") == "ws://localhost:9001"
    assert fake_game.default_url(ROOT / "config.yaml") == "ws://127.0.0.1:8765"


# --- fake tracker scene --------------------------------------------------------

def test_fake_scene_covers_every_case_and_never_reuses_ids():
    scene = fake_tracker.FakeScene()
    v = MessageValidator()
    ids_per_frame, events = [], []
    fps = 30
    for n in range(30 * fps):                        # 30 s: more than two rounds
        t = n / fps
        hands, evs, _ = scene.at(t)
        text = frame(int(t * 1000), *[(i, x, y) for i, x, y, _ in hands])
        assert v.check(text)[1] == []                 # includes the ID-reuse check
        ids_per_frame.append({i for i, *_ in hands})
        events += [(t, hand_id) for hand_id, _, _ in evs]

    counts = [len(ids) for ids in ids_per_frame]
    assert max(counts) == 2                           # a second hand appears ...
    assert counts[-1] < 2 or counts.count(2) < len(counts) / 2   # ... and disappears
    assert 0 in counts                                # a period with no hands
    all_ids = sorted(set().union(*ids_per_frame))
    assert all_ids == list(range(1, len(all_ids) + 1)) and len(all_ids) >= 5

    # a select every ~4 s, always for the circling hand (#1 in the first round)
    assert [h for t, h in events if t < 13] == [1, 1, 1]
    gaps = [b - a for (a, _), (b, _) in zip(events, events[1:])]
    assert all(3.5 <= g <= 5.5 for g in gaps), gaps

    # after each period with no hands, the hand that appears has a brand-new id
    restarts = [n for n in range(1, len(counts)) if counts[n - 1] == 0 and counts[n] > 0]
    assert restarts
    for n in restarts:
        assert min(ids_per_frame[n]) > max(set().union(*ids_per_frame[:n]))
