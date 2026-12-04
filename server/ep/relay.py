"""The relay: Bandcamp and YouTube requests go out through a connected EP client's
internet connection instead of the server's (YouTube asks the server's IP to sign in).

The client cannot be dialled (it is behind NAT, maybe off the tailnet), so it dials in
over the API, and the server keeps a SOCKS5 proxy for its own programs:

- the client holds a control WebSocket open, ``/relay/control`` (``ep.api.relay``);
- yt-dlp and the Bandcamp HTTP client use ``socks5h://127.0.0.1:<port>`` (``proxy_url``;
  an ephemeral port in this process, never reachable from outside). The ``h``: the
  client resolves the host name, so CDNs answer for where the client is;
- each SOCKS ``CONNECT`` (ports 80 and 443 only) is sent to the newest client as
  ``{"open": <id>, "host": ..., "port": ...}``. The client dials the host and opens
  ``/relay/streams/<id>`` for it, then copies bytes both ways (binary messages), or
  answers ``{"failed": <id>, "error": ...}`` on the control socket;
- one WebSocket per TCP connection: no framing of our own, and each connection has its
  own flow control (a slow download holds up nothing else).

TLS stays end to end (yt-dlp ↔ YouTube): the client sees host names and encrypted bytes.

Nothing waits for a gone client: a SOCKS request without a client is refused at once
(network unreachable), the client has ``OPEN_TIMEOUT`` seconds to open a stream, and when
its control socket closes every stream it carried is closed at once and every pending
one refused. A client that vanishes without closing (sleep, network gone) is noticed by
uvicorn's WebSocket pings (20 s interval, 20 s timeout). The programs on the other end
then see a refused or closed connection and fail; the import job is then waiting for
proxy (``waiting_for_proxy``: ``ep.importers.framework.WaitingForProxy``).

Runs in the API process's event loop (``ep.main.lifespan``, with ``EP_RELAY``); the
import worker's threads only read ``connected`` and ``proxy_url``.
"""

import asyncio
import contextlib
import ipaddress
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

logger = logging.getLogger("ep.relay")

# Only web traffic goes through a client.
ALLOWED_PORTS = frozenset({80, 443})
# Seconds a SOCKS client has for its request, and a relay client to open a stream.
HANDSHAKE_TIMEOUT = 10.0
OPEN_TIMEOUT = 20.0
CHUNK = 64 * 1024

# SOCKS5 replies (RFC 1928).
_SUCCEEDED = 0x00
_GENERAL_FAILURE = 0x01
_NOT_ALLOWED = 0x02
_NETWORK_UNREACHABLE = 0x03
_HOST_UNREACHABLE = 0x04
_COMMAND_NOT_SUPPORTED = 0x07
_ADDRESS_NOT_SUPPORTED = 0x08


class _SocksError(Exception):
    """A SOCKS request this proxy does not serve; ``reply`` is sent if not None."""

    def __init__(self, message: str, reply: int | None = None) -> None:
        super().__init__(message)
        self.reply = reply


class _OpenFailed(Exception):
    """The client could not open the stream (it reported why, or it went away)."""


@dataclass(eq=False)
class _Client:
    websocket: WebSocket
    name: str
    streams: set[_Stream] = field(default_factory=set)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, message: dict) -> None:
        async with self.send_lock:
            await self.websocket.send_json(message)


@dataclass(eq=False)
class _Stream:
    id: str
    host: str
    port: int
    client: _Client
    # The client's stream WebSocket, once it opened it (or why it could not).
    opened: asyncio.Future[WebSocket]
    # Set when the stream is over: the stream endpoint returns then.
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    # The SOCKS connection's task: cancelled when the client goes away.
    task: asyncio.Task | None = None

    @property
    def label(self) -> str:
        return f"{self.host}:{self.port}"


class Relay:
    """The relay of this process (``RELAY``): started by the API's lifespan."""

    def __init__(self) -> None:
        self._clients: list[_Client] = []
        self._streams: dict[str, _Stream] = {}
        self._server: asyncio.Server | None = None
        self.port: int | None = None
        # Called (in the event loop) each time a client connects: queues the jobs that
        # wait for one (``ep.main``).
        self.on_connect: Callable[[], None] | None = None

    # Read from any thread.

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def connected(self) -> bool:
        """Whether a client is connected (requests can go out through it)."""
        return self._server is not None and bool(self._clients)

    @property
    def clients(self) -> list[str]:
        return [client.name for client in self._clients]

    def proxy_url(self) -> str | None:
        """The SOCKS proxy for programs of this host, if a client is connected."""
        return f"socks5h://127.0.0.1:{self.port}" if self.connected else None

    # The event loop's.

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve_socks, host, port)
        self.port = self._server.sockets[0].getsockname()[1]
        logger.info("relay: SOCKS5 proxy on %s:%d, waiting for an EP client", host, self.port)

    async def stop(self) -> None:
        if self._server is None:
            return
        server, self._server = self._server, None
        server.close()
        for client in list(self._clients):
            self._drop_client(client)
            with contextlib.suppress(Exception):
                await client.websocket.close()
        with contextlib.suppress(Exception):
            await server.wait_closed()
        self.port = None

    async def serve_client(self, websocket: WebSocket, name: str) -> None:
        """A client's control socket (``/relay/control``), until it closes."""
        await websocket.accept()
        client = _Client(websocket, name)
        self._clients.append(client)
        logger.info("relay: client %s connected (%d connected)", name, len(self._clients))
        if self.on_connect is not None:
            self.on_connect()
        try:
            while True:
                message = await websocket.receive_json()
                if isinstance(message, dict) and isinstance(message.get("failed"), str):
                    self._open_failed(client, message["failed"], str(message.get("error", "")))
        except WebSocketDisconnect:
            pass
        except Exception as e:  # a malformed message: drop the client, it reconnects
            logger.warning("relay: client %s: %s", name, e)
            with contextlib.suppress(Exception):
                await websocket.close(code=1003)
        finally:
            self._drop_client(client)
            logger.info("relay: client %s disconnected (%d connected)", name, len(self._clients))

    async def serve_stream(self, websocket: WebSocket, stream_id: str) -> None:
        """A client's WebSocket for one stream (``/relay/streams/{id}``): handed to the
        waiting SOCKS connection, which copies through it until it ends."""
        stream = self._streams.get(stream_id)
        if stream is None or stream.opened.done():
            await websocket.close(code=4404)  # timed out, or the SOCKS client left
            return
        await websocket.accept()
        if stream.opened.done():  # timed out while accepting
            await websocket.close(code=4404)
            return
        stream.opened.set_result(websocket)
        await stream.finished.wait()

    def _open_failed(self, client: _Client, stream_id: str, error: str) -> None:
        stream = self._streams.get(stream_id)
        if stream is not None and stream.client is client and not stream.opened.done():
            stream.opened.set_exception(_OpenFailed(error or "the client could not connect"))

    def _drop_client(self, client: _Client) -> None:
        """The client is gone: refuse its pending streams, close its open ones."""
        with contextlib.suppress(ValueError):
            self._clients.remove(client)
        for stream in list(client.streams):
            if not stream.opened.done():
                stream.opened.set_exception(_OpenFailed("the client disconnected"))
            elif stream.task is not None:
                stream.task.cancel()

    async def _serve_socks(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            try:
                host, port = await asyncio.wait_for(
                    _socks_request(reader, writer), HANDSHAKE_TIMEOUT
                )
            except _SocksError as e:
                if e.reply is not None:
                    await _reply(writer, e.reply)
                logger.warning("relay: refused a SOCKS request: %s", e)
                return
            except TimeoutError, OSError, asyncio.IncompleteReadError:
                return
            if port not in ALLOWED_PORTS:
                logger.warning("relay: refused %s:%d (only ports 80 and 443)", host, port)
                await _reply(writer, _NOT_ALLOWED)
                return
            if not self._clients:
                logger.info("relay: no client for %s:%d", host, port)
                await _reply(writer, _NETWORK_UNREACHABLE)
                return
            await self._relay(self._clients[-1], host, port, reader, writer)
        except asyncio.CancelledError:
            pass  # the client went away (``_drop_client``) or the server stops
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _relay(
        self,
        client: _Client,
        host: str,
        port: int,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        stream = _Stream(uuid.uuid4().hex, host, port, client, loop.create_future())
        stream.task = asyncio.current_task()
        self._streams[stream.id] = stream
        client.streams.add(stream)
        websocket: WebSocket | None = None
        try:
            try:
                async with asyncio.timeout(OPEN_TIMEOUT):
                    await client.send({"open": stream.id, "host": host, "port": port})
                    websocket = await stream.opened
            except (_OpenFailed, TimeoutError, WebSocketDisconnect, RuntimeError, OSError) as e:
                reason = str(e) or f"no stream within {OPEN_TIMEOUT:.0f} s"
                logger.info("relay: %s via %s failed: %s", stream.label, client.name, reason)
                await _reply(writer, _HOST_UNREACHABLE)
                return
            await _reply(writer, _SUCCEEDED)
            await _copy(reader, writer, websocket)
        finally:
            self._streams.pop(stream.id, None)
            client.streams.discard(stream)
            if websocket is not None and websocket.client_state is WebSocketState.CONNECTED:
                with contextlib.suppress(Exception):
                    await websocket.close()
            stream.finished.set()
            if not stream.opened.done():
                stream.opened.cancel()


RELAY = Relay()


async def _socks_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[str, int]:
    """Read a SOCKS5 greeting (no authentication) and a CONNECT request: host and port."""
    version, count = await reader.readexactly(2)
    if version != 5:
        raise _SocksError(f"not SOCKS5 (version {version})")
    if 0 not in await reader.readexactly(count):
        writer.write(b"\x05\xff")
        raise _SocksError("the client needs authentication")
    writer.write(b"\x05\x00")
    await writer.drain()
    version, command, _, address_type = await reader.readexactly(4)
    if version != 5:
        raise _SocksError(f"not SOCKS5 (version {version})", _GENERAL_FAILURE)
    if address_type == 1:
        host = str(ipaddress.IPv4Address(await reader.readexactly(4)))
    elif address_type == 3:
        (length,) = await reader.readexactly(1)
        try:
            host = (await reader.readexactly(length)).decode("ascii")
        except UnicodeDecodeError as e:
            raise _SocksError("a host name that is not ASCII", _GENERAL_FAILURE) from e
    elif address_type == 4:
        host = str(ipaddress.IPv6Address(await reader.readexactly(16)))
    else:
        raise _SocksError(f"address type {address_type}", _ADDRESS_NOT_SUPPORTED)
    port = int.from_bytes(await reader.readexactly(2))
    if command != 1:
        raise _SocksError(f"command {command} (only CONNECT)", _COMMAND_NOT_SUPPORTED)
    return host, port


async def _reply(writer: asyncio.StreamWriter, code: int) -> None:
    writer.write(bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0]))
    with contextlib.suppress(OSError):
        await writer.drain()


async def _copy(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, websocket: WebSocket
) -> None:
    """Copy both ways until either side ends; then both are closed (by the caller)."""

    async def up() -> None:  # the SOCKS client → the relay client
        while data := await reader.read(CHUNK):
            await websocket.send_bytes(data)

    async def down() -> None:  # the relay client → the SOCKS client
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if data := message.get("bytes"):
                writer.write(data)
                await writer.drain()

    tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
