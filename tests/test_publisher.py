"""Publisher tests: a real server on 127.0.0.1 with a free port, real WebSocket clients."""

import asyncio
import base64
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from publisher import MAX_PENDING_EVENTS, Publisher, PublisherError

ROOT = Path(__file__).resolve().parent.parent


def sample(name):
    return json.loads((ROOT / "contracts" / name).read_text(encoding="utf-8"))


def wait_for(condition, timeout=5.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {what}")


def publisher_threads():
    return [t for t in threading.enumerate() if t.name == "publisher" and t.is_alive()]


@pytest.fixture
def pub():
    logs = []
    p = Publisher("127.0.0.1", 0, log=logs.append)
    p.logs = logs
    p.start()
    yield p
    p.stop()
    assert not publisher_threads()


def client(pub, sock=None, **kwargs):
    """Connect and wait until the server has registered the client."""
    before = pub.client_count
    ws = connect(f"ws://127.0.0.1:{pub.port}", sock=sock, proxy=None, open_timeout=5,
                 close_timeout=1, legacy=True, **kwargs)
    wait_for(lambda: pub.client_count > before, what="server to register the client")
    return ws


def slow_client(pub):
    """A client that does not read: tiny receive buffer and receive queue."""
    sock = socket.create_connection(("127.0.0.1", pub.port))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    return client(pub, sock=sock, max_queue=2)


def recv_json(ws, timeout=5.0):
    return json.loads(ws.recv(timeout=timeout))


def big_hands(n=100):
    return [(i, (i % 10) / 10, (i // 10 % 10) / 10, 0.9) for i in range(n)]


# --- contract ------------------------------------------------------------

def test_client_receives_frame_and_event_matching_the_samples(pub):
    ws = client(pub)
    pub.publish_frame(152340, [(1, 0.42, 0.63, 0.94), (3, 0.77, 0.18, 0.88)])
    assert recv_json(ws) == sample("frame.sample.json")
    pub.publish_event("select", 1, 0.42, 0.63, 153400)
    assert recv_json(ws) == sample("event.sample.json")
    ws.close()


def test_hands_can_be_dicts_from_messages_hand(pub):
    import messages
    ws = client(pub)
    pub.publish_frame(152340, [messages.hand(1, 0.42, 0.63, 0.94), messages.hand(3, 0.77, 0.18, 0.88)])
    assert recv_json(ws) == sample("frame.sample.json")
    ws.close()


def test_empty_frame(pub):
    ws = client(pub)
    pub.publish_frame(152373, [])
    assert recv_json(ws) == sample("frame_empty.sample.json")
    ws.close()


def test_one_json_object_per_websocket_message(pub):
    ws = client(pub)
    pub.publish_frame(1, [(1, 0.5, 0.5, 0.9)])
    text = ws.recv(timeout=5)
    assert isinstance(text, str) and isinstance(json.loads(text), dict)
    ws.close()


def test_invalid_data_raises_in_the_caller(pub):
    with pytest.raises(ValueError):
        pub.publish_frame(1, [(1, 1.5, 0.5, 0.9)])
    with pytest.raises(ValueError):
        pub.publish_event("select", 1, 0.5, -0.1, 1)


def test_pending_events_go_first_and_only_the_newest_frame_is_sent(pub):
    ws = client(pub)

    async def burst():   # runs in the server loop: all three queued before any send
        pub._queue_frame('{"type":"frame","version":1,"timestamp_ms":1,"hands":[]}')
        pub._queue_frame('{"type":"frame","version":1,"timestamp_ms":2,"hands":[]}')
        pub._queue_event('{"type":"event","version":1,"timestamp_ms":2,"name":"select",'
                         '"hand_id":1,"x":0.5,"y":0.5}')

    asyncio.run_coroutine_threadsafe(burst(), pub._loop).result(5)
    first, second = recv_json(ws), recv_json(ws)
    assert first["type"] == "event"
    assert second == {"type": "frame", "version": 1, "timestamp_ms": 2, "hands": []}
    with pytest.raises(TimeoutError):
        ws.recv(timeout=0.2)            # frame 1 was replaced, never sent
    ws.close()


# --- several clients -------------------------------------------------------

def test_every_client_receives_every_message(pub):
    clients = [client(pub) for _ in range(3)]
    assert pub.client_count == 3
    pub.publish_frame(10, [(1, 0.1, 0.2, 0.9)])
    pub.publish_event("select", 1, 0.1, 0.2, 10)
    for ws in clients:
        got = [recv_json(ws), recv_json(ws)]
        assert sorted(m["type"] for m in got) == ["event", "frame"]
        ws.close()


def raw_client(pub):
    """A WebSocket client on a plain socket: handshake by hand, no background
    thread, so the test fully controls how the connection ends."""
    before = pub.client_count
    sock = socket.create_connection(("127.0.0.1", pub.port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{pub.port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(1024)
        assert chunk, "server closed during the handshake"
        response += chunk
    assert response.startswith(b"HTTP/1.1 101"), response
    wait_for(lambda: pub.client_count > before, what="server to register the raw client")
    return sock


@pytest.mark.parametrize("how", ["reset", "no_close_frame"])
def test_abrupt_disconnect_does_not_affect_others(pub, how):
    good = client(pub)
    bad = raw_client(pub)
    assert pub.client_count == 2
    if how == "reset":
        # TCP reset (linger on, 0 s): like a crashed game or a killed process.
        linger = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
        bad.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
    bad.close()                     # "no_close_frame": TCP close, no WebSocket close

    # 200 frames with an event every 10th frame. Not one event per frame: a burst
    # of 100+ events faster than a slow CI machine can send them would (correctly)
    # get the good game dropped by the pending-events limit, which is not what
    # this test is about.
    sent_events = list(range(0, 200, 10))
    for t in range(200):
        pub.publish_frame(t, [(1, 0.5, 0.5, 0.9)])
        if t in sent_events:
            pub.publish_event("select", 1, 0.5, 0.5, t)
        time.sleep(0.001)

    # What matters most: the other game gets every event, and the server keeps running.
    events = []
    try:
        while len(events) < len(sent_events):
            msg = recv_json(good)
            if msg["type"] == "event":
                events.append(msg["timestamp_ms"])
    except ConnectionClosed as e:
        raise AssertionError(f"the good game was disconnected: {e}; log: {pub.logs}") from None
    assert events == sent_events
    assert pub.running
    assert not any("too slow" in line for line in pub.logs), pub.logs
    # And the server notices that the broken game is gone.
    wait_for(lambda: pub.client_count == 1, timeout=10,
             what="server to notice the disconnect")
    good.close()


def test_client_that_connects_late_gets_only_new_messages(pub):
    for t in range(50):
        pub.publish_frame(t, [])        # nobody listening: dropped
    pub.publish_event("select", 1, 0.5, 0.5, 49)
    ws = client(pub)
    pub.publish_frame(100, [(1, 0.5, 0.5, 0.9)])
    assert recv_json(ws)["timestamp_ms"] == 100
    ws.close()


# --- slow clients ------------------------------------------------------------

def test_slow_client_does_not_block_publish_and_gets_all_events(pub):
    fast = client(pub)
    slow = slow_client(pub)
    received_fast = []
    last_event = 980                        # events at t = 0, 20, ..., 980
    reader = threading.Thread(
        target=lambda: received_fast.extend(_read_until(fast, "event", last_event)))
    reader.start()

    hands = big_hands()
    n_frames, slowest_call = 1000, 0.0
    start = time.perf_counter()
    for t in range(n_frames):
        t0 = time.perf_counter()
        pub.publish_frame(t, hands)
        if t % 20 == 0:
            pub.publish_event("select", 1, 0.5, 0.5, t)
        slowest_call = max(slowest_call, time.perf_counter() - t0)
    total = time.perf_counter() - start
    assert slowest_call < 0.05, f"a publish call took {slowest_call * 1000:.0f} ms"
    assert total < 2.0, f"{n_frames} publish calls took {total:.2f} s"

    reader.join(10)
    assert [m["timestamp_ms"] for m in received_fast if m["type"] == "event"] == \
        list(range(0, n_frames, 20))

    # Now the slow client reads: every event arrives, in order; old frames were skipped.
    got = _read_until(slow, "frame", n_frames - 1)
    events = [m["timestamp_ms"] for m in got if m["type"] == "event"]
    frames = [m for m in got if m["type"] == "frame"]
    assert events == list(range(0, n_frames, 20))
    assert frames[-1]["timestamp_ms"] == n_frames - 1          # newest frame arrives
    assert len(frames) < n_frames                               # some were skipped
    assert pub.client_count == 2                                # nobody was dropped
    fast.close()
    slow.close()


def _read_until(ws, kind, timestamp_ms, timeout=10.0):
    """Read messages until one of this type with this timestamp arrives."""
    got, end = [], time.monotonic() + timeout
    while time.monotonic() < end:
        msg = recv_json(ws)
        got.append(msg)
        if msg["type"] == kind and msg["timestamp_ms"] == timestamp_ms:
            return got
    raise AssertionError(f"no {kind} with timestamp {timestamp_ms} within {timeout} s")


def test_too_many_pending_events_closes_only_that_client(pub):
    fast = client(pub)
    slow = slow_client(pub)
    fast_events = []
    fast_closed = []
    stop_reading = threading.Event()

    def read_fast():
        while not stop_reading.is_set():
            try:
                msg = recv_json(fast, timeout=0.2)
            except TimeoutError:
                continue
            except ConnectionClosed as e:
                fast_closed.append(e)
                return
            if msg["type"] == "event":
                fast_events.append(msg["timestamp_ms"])

    reader = threading.Thread(target=read_fast)
    reader.start()
    hands = big_hands(200)
    sent = 0
    deadline = time.monotonic() + 30
    while pub.client_count == 2 and time.monotonic() < deadline:
        pub.publish_frame(sent, hands)      # big frames fill the slow client's socket
        for _ in range(3):
            pub.publish_event("select", 1, 0.5, 0.5, sent)
            sent += 1
        time.sleep(0.005)                   # gentle enough for the fast client, also on CI
    assert not fast_closed, f"the reading game was dropped: {fast_closed[0]}; log: {pub.logs}"
    assert pub.client_count == 1, "slow client was not dropped"
    dropped = [line for line in pub.logs if "too slow" in line]
    slow_port = slow.socket.getsockname()[1]
    assert len(dropped) == 1 and f":{slow_port} " in dropped[0], pub.logs

    # The fast client is still connected and gets every event, also new ones.
    pub.publish_event("select", 1, 0.5, 0.5, sent)
    wait_for(lambda: len(fast_events) == sent + 1, timeout=10, what="all events at fast client")
    stop_reading.set()
    reader.join()
    assert sent > MAX_PENDING_EVENTS

    # The slow client finds its connection closed with code 1008 after the buffered data.
    with pytest.raises(ConnectionClosed) as info:
        while True:
            slow.recv(timeout=10)
    assert info.value.rcvd is None or info.value.rcvd.code == 1008
    fast.close()


# --- lifecycle ---------------------------------------------------------------

def test_publish_before_start_and_after_stop_is_harmless():
    p = Publisher("127.0.0.1", 0, log=lambda _: None)
    p.publish_frame(1, [])
    p.publish_event("select", 1, 0.5, 0.5, 1)
    assert p.client_count == 0
    p.start()
    p.stop()
    p.publish_frame(2, [])
    p.publish_event("select", 1, 0.5, 0.5, 2)
    p.stop()                                # twice is fine
    assert not publisher_threads()


def test_stop_closes_clients_and_leaves_no_thread_or_socket():
    p = Publisher("127.0.0.1", 0, log=lambda _: None).start()
    port = p.port
    ws = client(p)
    p.stop()
    assert not publisher_threads()
    with pytest.raises(ConnectionClosed) as info:
        ws.recv(timeout=5)
    assert info.value.rcvd is not None and info.value.rcvd.code == 1001
    # the port is free again
    with Publisher("127.0.0.1", port, log=lambda _: None):
        pass


def test_context_manager():
    with Publisher("127.0.0.1", 0, log=lambda _: None) as p:
        assert p.running and p.port > 0
    assert not p.running
    assert not publisher_threads()


def test_port_in_use_gives_clear_error():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(PublisherError, match=f"Port {port} is already in use"):
            Publisher("127.0.0.1", port).start()
    assert not publisher_threads()


def test_fake_tracker_port_in_use_short_message_no_traceback(tmp_path):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        config = (ROOT / "config.yaml").read_text(encoding="utf-8")
        config = config.replace("port: 8765", f"port: {port}")
        config = config.replace("model_path: models/", f"model_path: {ROOT.as_posix()}/models/")
        (tmp_path / "config.yaml").write_text(config, encoding="utf-8")
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "fake_tracker.py"),
                            "--config", str(tmp_path / "config.yaml"), "--seconds", "1"],
                           capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert f"Port {port} is already in use" in r.stderr
    assert "Traceback" not in r.stderr + r.stdout


def test_fake_tracker_run_sends_valid_messages():
    """fake_tracker.run() through a real client, checked by the fake game's validator."""
    from fake_game import MessageValidator
    sys.path.insert(0, str(ROOT / "scripts"))
    import fake_tracker

    with Publisher("127.0.0.1", 0, log=lambda _: None) as p:
        ws = client(p)
        stats = {}
        fake_tracker.run(p, 100, 0.5, io.StringIO(), stats)
        validator, ids, n = MessageValidator(), set(), 0
        try:
            while True:
                msg, problems = validator.check(ws.recv(timeout=0.5))
                assert problems == []
                n += 1
                ids |= {h["id"] for h in msg["hands"]}
        except TimeoutError:
            pass
        ws.close()
    assert stats["frames"] >= 40            # about 100 FPS for 0.5 s
    assert n > 0
    assert ids == {1}                       # in the first 0.5 s only hand A is visible
