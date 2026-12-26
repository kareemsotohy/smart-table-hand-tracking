"""WebSocket server that sends hand messages to every connected game.

    with Publisher("127.0.0.1", 8765) as pub:
        pub.publish_frame(timestamp_ms, [(hand_id, x, y, confidence), ...])
        pub.publish_event("select", hand_id, x, y, timestamp_ms)

The server runs in a background thread with its own asyncio loop. The publish
methods only hand the message to that loop, so they never block the tracker.

Each client has its own sender:
  - events are queued and always delivered, in order;
  - of the frames, only the newest one waits, so a slow client skips frames;
  - pending events are sent before the newest frame;
  - a client with more than MAX_PENDING_EVENTS unsent events is disconnected.
A slow or broken client never slows down the tracker or the other clients.
Messages are built with messages.py (format: docs/message-format.md).
"""

import asyncio
import json
import socket
import sys
import threading
from collections import deque

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

import messages

MAX_PENDING_EVENTS = 100
START_TIMEOUT = 5.0     # seconds for the server to start listening
STOP_TIMEOUT = 5.0      # seconds for stop() to close connections and the thread
CLOSE_TIMEOUT = 1.0     # seconds a client gets to answer a close request
# Keep the buffers under each connection small. Otherwise the operating system
# queues many old frames for a slow game (hundreds on Windows) before "only the
# newest frame" can take effect, and that game would see old hand positions.
WRITE_LIMIT = 4096      # bytes waiting in the connection before a send waits
SOCKET_SEND_BUFFER = 8192


class PublisherError(RuntimeError):
    """The server cannot start, for example because the port is in use."""


def _log(message):
    print(message, file=sys.stderr)


def _to_json(message):
    return json.dumps(message, separators=(",", ":"))


def _hand(h):
    """A hand given as a dict like messages.hand() makes, or an (id, x, y, confidence) tuple."""
    if isinstance(h, dict):
        return messages.hand(h["id"], h["x"], h["y"], h["confidence"])
    return messages.hand(*h)


class _Client:
    def __init__(self, connection):
        self.connection = connection
        self.events = deque()   # JSON texts, all sent in order
        self.frame = None       # newest JSON frame not sent yet
        self.wake = asyncio.Event()
        self.dropped = False    # disconnected by us for being too slow

    @property
    def name(self):
        address = self.connection.remote_address
        return f"{address[0]}:{address[1]}" if address else "client"


class Publisher:
    def __init__(self, host="127.0.0.1", port=8765, *, log=_log):
        """port 0 picks a free port (see .port after start()).
        log: receives one-line status messages and warnings.
        """
        self.host = host
        self.port = port
        self._log = log
        self._loop = None
        self._thread = None
        self._server = None
        self._clients = set()   # only touched in the server thread

    # --- start / stop ------------------------------------------------------

    def start(self):
        """Start listening. Raises PublisherError if the port cannot be used."""
        if self._thread is not None:
            return self
        started = threading.Event()
        failure = []

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                self._server = loop.run_until_complete(self._start_server())
            except Exception as e:  # noqa: BLE001 - reported to start()
                failure.append(e)
                loop.close()
                started.set()
                return
            self._loop = loop
            started.set()
            try:
                loop.run_forever()
            finally:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=run, name="publisher", daemon=True)
        self._thread.start()
        if not started.wait(START_TIMEOUT):
            self.stop()
            raise PublisherError(f"WebSocket server did not start within {START_TIMEOUT:g} s.")
        if failure:
            self._thread.join()
            self._thread = None
            raise self._start_error(failure[0]) from None
        return self

    def _start_error(self, e):
        where = f"{self.host}:{self.port}"
        if isinstance(e, OSError) and (e.errno in (98, 48, 10048)
                                       or getattr(e, "winerror", None) == 10048):
            return PublisherError(
                f"Port {self.port} is already in use on {self.host}. Stop the other "
                "program using it (maybe another tracker) or change 'port' in config.yaml.")
        if isinstance(e, OSError):
            return PublisherError(f"Cannot start the WebSocket server on {where}: "
                                  f"{e.strerror or e}. Check 'host' and 'port' in config.yaml.")
        return PublisherError(f"Cannot start the WebSocket server on {where}: {e}")

    async def _start_server(self):
        server = await serve(
            self._handle, self.host, self.port,
            compression=None,           # messages are tiny; skip the CPU cost and delay
            close_timeout=CLOSE_TIMEOUT,
            write_limit=WRITE_LIMIT,
        )
        self.port = server.sockets[0].getsockname()[1]
        return server

    def stop(self):
        """Close all connections, stop the server and its thread. Safe to call twice."""
        thread, loop = self._thread, self._loop
        if thread is None:
            return
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
            try:
                future.result(STOP_TIMEOUT)
            except Exception:  # noqa: BLE001 - shutting down anyway
                pass
            loop.call_soon_threadsafe(loop.stop)
        thread.join(STOP_TIMEOUT)
        self._thread = self._loop = self._server = None

    async def _shutdown(self):
        server = self._server
        if server is None:
            return
        server.close()          # stops listening and closes every connection (1001)
        try:
            await asyncio.wait_for(server.wait_closed(), STOP_TIMEOUT - 1)
        except TimeoutError:
            for client in list(self._clients):
                client.connection.transport.abort()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    @property
    def running(self):
        return self._loop is not None

    @property
    def client_count(self):
        return len(self._clients)

    # --- publish (called from the tracker thread, never blocks) -------------

    def publish_frame(self, timestamp_ms, hands):
        """Send a frame to every client. hands: (id, x, y, confidence) tuples or
        dicts from messages.hand(); [] when no hand is visible.
        Raises ValueError for invalid data (for example x outside 0-1).
        """
        text = _to_json(messages.frame(timestamp_ms, [_hand(h) for h in hands]))
        self._call(self._queue_frame, text)

    def publish_event(self, name, hand_id, x, y, timestamp_ms):
        """Send an event to every client. Raises ValueError for invalid data."""
        text = _to_json(messages.event(timestamp_ms, hand_id, x, y, name=name))
        self._call(self._queue_event, text)

    def _call(self, function, text):
        loop = self._loop
        if loop is None:
            return                      # not started or stopped: nothing to do
        try:
            loop.call_soon_threadsafe(function, text)
        except RuntimeError:
            pass                        # loop closed while stopping

    # --- server thread ---------------------------------------------------

    def _queue_frame(self, text):
        for client in self._clients:
            client.frame = text         # older unsent frame is replaced
            client.wake.set()

    def _queue_event(self, text):
        for client in list(self._clients):
            client.events.append(text)
            client.wake.set()
            if len(client.events) > MAX_PENDING_EVENTS:
                self._drop(client)

    def _drop(self, client):
        self._clients.discard(client)
        client.dropped = True
        self._log(f"Warning: game {client.name} is too slow: more than "
                  f"{MAX_PENDING_EVENTS} events waiting. Closing its connection.")
        asyncio.ensure_future(client.connection.close(1008, "too slow, too many pending events"))

    async def _handle(self, connection):
        client = _Client(connection)
        sock = connection.transport.get_extra_info("socket")
        if SOCKET_SEND_BUFFER and sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_SEND_BUFFER)
        self._clients.add(client)
        self._log(f"Game connected from {client.name} ({self.client_count} connected).")
        sender = asyncio.create_task(self._send_loop(client))
        try:
            async for _ in connection:  # games send nothing we need; keep reading so
                pass                    # pings and close requests are handled
        except ConnectionClosed:
            pass                        # also abrupt disconnects
        except Exception as e:  # noqa: BLE001 - one client must never stop the server
            self._log(f"Warning: error with game {client.name}: {e!r}")
        finally:
            self._clients.discard(client)
            sender.cancel()
            if not client.dropped:
                self._log(f"Game disconnected: {client.name} "
                          f"({self.client_count} connected).")

    async def _send_loop(self, client):
        connection = client.connection
        try:
            while True:
                await client.wake.wait()
                client.wake.clear()
                while client.events or client.frame is not None:
                    while client.events:
                        await connection.send(client.events.popleft())
                    if client.frame is not None:
                        text, client.frame = client.frame, None
                        await connection.send(text)
        except ConnectionClosed:
            pass
