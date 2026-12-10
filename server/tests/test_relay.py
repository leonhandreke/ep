"""The relay (``ep.relay``): SOCKS5 in, the client's WebSockets out; jobs that wait for a
client (``waiting_for_proxy``) and go on when one connects."""

import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session
from starlette.websockets import WebSocketDisconnect

import ep.main
import ep.relay
from ep.api.deps import get_session
from ep.importers.framework import Importer, job_work_dir
from ep.importers.youtube import YouTubeImporter
from ep.jobs.queue import create_import
from ep.jobs.tasks import recover_interrupted_jobs, release_waiting_jobs
from ep.main import app
from ep.models import ImportKind, JobState
from ep.relay import RELAY
from ep.settings import Settings, get_settings
from tests.fakes import SINGLE_VIDEO, FakeYtDlp, web_transport
from tests.imports import get_job, run_queued

TIMEOUT = 5.0
PROXY = "socks5h://127.0.0.1:1080"


# The relay over real sockets: the API's lifespan starts it (``EP_RELAY``).


@pytest.fixture
def relay_client(
    session: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    relayed = settings.model_copy(update={"relay": True})
    monkeypatch.setattr(ep.main, "get_settings", lambda: relayed)
    monkeypatch.setattr(ep.relay, "ALLOWED_PORTS", frozenset({443, 9}))
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_settings] = lambda: relayed
    with TestClient(app) as client:
        connected: list[str] = []
        RELAY.on_connect = lambda: connected.append("client")  # no database here
        yield client
    app.dependency_overrides.clear()
    assert not RELAY.running


def socks_connect(host: str, port: int) -> tuple[socket.socket, int]:
    """A SOCKS5 CONNECT to the relay: the socket and the reply code."""
    assert RELAY.port is not None
    sock = socket.create_connection(("127.0.0.1", RELAY.port), timeout=TIMEOUT)
    sock.sendall(b"\x05\x01\x00")
    assert sock.recv(2) == b"\x05\x00"
    name = host.encode()
    sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + port.to_bytes(2))
    reply = recv_exactly(sock, 10)
    return sock, reply[1]


def recv_exactly(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        assert chunk, f"closed after {data!r}"
        data += chunk
    return data


class SocksCall:
    """A SOCKS CONNECT in a thread (it waits for the test's relay client)."""

    def __init__(self, host: str = "example.com", port: int = 443) -> None:
        self.sock: socket.socket | None = None
        self.reply: int | None = None
        self.thread = threading.Thread(target=self._run, args=(host, port))
        self.thread.start()

    def _run(self, host: str, port: int) -> None:
        self.sock, self.reply = socks_connect(host, port)

    def result(self) -> tuple[socket.socket, int]:
        self.thread.join(TIMEOUT)
        assert self.sock is not None and self.reply is not None
        return self.sock, self.reply


def test_relays_a_connection_through_the_client(relay_client: TestClient) -> None:
    assert relay_client.get("/api/relay").json() == {"enabled": True, "clients": []}
    with relay_client.websocket_connect("/api/relay/control?name=kreuzberg") as control:
        assert relay_client.get("/api/relay").json() == {"enabled": True, "clients": ["kreuzberg"]}
        call = SocksCall("www.youtube.com", 443)
        message = control.receive_json()
        assert (message["host"], message["port"]) == ("www.youtube.com", 443)
        with relay_client.websocket_connect(f"/api/relay/streams/{message['open']}") as stream:
            sock, reply = call.result()
            assert reply == 0
            sock.sendall(b"ping")
            assert stream.receive_bytes() == b"ping"
            stream.send_bytes(b"pong")
            assert recv_exactly(sock, 4) == b"pong"
            # The remote end closes: so does the SOCKS connection.
            stream.close()
            assert sock.recv(1) == b""
        sock.close()


def test_a_client_that_disconnects_closes_its_streams(relay_client: TestClient) -> None:
    with relay_client.websocket_connect("/api/relay/control") as control:
        call = SocksCall()
        stream_id = control.receive_json()["open"]
        stream = relay_client.websocket_connect(f"/api/relay/streams/{stream_id}").__enter__()
        sock, reply = call.result()
        assert reply == 0
        pending = SocksCall()
        assert "open" in control.receive_json()  # never opened
    # The control socket is closed: the open stream ends, the pending one is refused,
    # and a new request is refused at once.
    assert sock.recv(1) == b""
    assert pending.result()[1] == 0x04
    assert socks_connect("example.com", 443)[1] == 0x03
    assert relay_client.get("/api/relay").json()["clients"] == []
    stream.__exit__(None, None, None)


def test_refusals(relay_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert socks_connect("example.com", 443)[1] == 0x03  # no client
    with relay_client.websocket_connect("/api/relay/control") as control:
        assert socks_connect("example.com", 22)[1] == 0x02  # not a web port
        call = SocksCall()
        stream_id = control.receive_json()["open"]
        control.send_json({"failed": stream_id, "error": "connection refused"})
        assert call.result()[1] == 0x04
        # A stream the client opens too late is turned away.
        monkeypatch.setattr(ep.relay, "OPEN_TIMEOUT", 0.2)
        call = SocksCall()
        stream_id = control.receive_json()["open"]
        assert call.result()[1] == 0x04
        with (  # closed with 4404 before accepting
            pytest.raises(WebSocketDisconnect) as closed,
            relay_client.websocket_connect(f"/api/relay/streams/{stream_id}") as late,
        ):
            late.receive_bytes()
        assert closed.value.code == 4404


def test_control_is_refused_without_the_relay(client: TestClient) -> None:
    assert client.get("/api/relay").json() == {"enabled": False, "clients": []}
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect("/api/relay/control") as control,
    ):
        control.receive_json()
    assert closed.value.code == 4403


# Jobs


@pytest.fixture
def relayed(settings: Settings) -> Settings:
    return settings.model_copy(update={"relay": True})


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The relay's proxy URL as jobs see it: ``[PROXY]`` (a client connected) or
    ``[None]``; change it to connect or disconnect."""
    url: list[str | None] = [None]
    monkeypatch.setattr(RELAY, "proxy_url", lambda: url[0])
    return url


@pytest.fixture
def run_youtube(
    session: Session, job_queue: InMemoryConnector, relayed: Settings, ytdlp: FakeYtDlp
) -> Any:
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }
    return lambda: run_queued(session, job_queue, relayed, importers=importers)


def test_a_job_waits_for_a_client_and_goes_through_it(
    client: TestClient,
    session: Session,
    run_youtube: Any,
    ytdlp: FakeYtDlp,
    proxy: list[str | None],
) -> None:
    job = create_import(session, ImportKind.youtube, SINGLE_VIDEO)
    session.commit()
    assert run_youtube() == {job.id: JobState.waiting_for_proxy}
    assert ytdlp.proxies == []  # nothing went out directly
    summary = client.get("/api/imports/summary").json()
    assert (summary["waiting_for_proxy"], summary["queued"]) == (1, 0)
    read = get_job(client, str(job.id))
    assert read["log"][-1]["message"] == (
        "no EP client is connected to lend its connection: waiting for proxy"
    )
    assert run_youtube() == {}  # not queued: it waits

    proxy[0] = PROXY
    assert release_waiting_jobs(session, "an EP client connected") == [job.id]
    assert run_youtube() == {job.id: JobState.done}
    assert ytdlp.proxies == [PROXY, PROXY]  # metadata and download
    messages = [entry["message"] for entry in get_job(client, str(job.id))["log"]]
    assert "an EP client connected: queued again" in messages


def test_a_job_whose_client_disconnects_waits_and_resumes(
    session: Session,
    run_youtube: Any,
    ytdlp: FakeYtDlp,
    proxy: list[str | None],
    relayed: Settings,
) -> None:
    proxy[0] = PROXY
    job = create_import(session, ImportKind.youtube, SINGLE_VIDEO)
    session.commit()

    def disconnect(url: str) -> None:
        if ytdlp.metadata_calls:  # the download, after the metadata: the client leaves
            proxy[0] = None
            ytdlp.failing_downloads.add(url)

    ytdlp.on_call = disconnect
    assert run_youtube() == {job.id: JobState.waiting_for_proxy}
    session.refresh(job)
    assert job.log[-1]["message"] == "the EP client disconnected: waiting for proxy"
    assert (job.proposal or {}).get("issues", []) == []  # no download_failed issue
    assert job_work_dir(relayed.library_dir, job.id).exists()  # kept for the resume

    ytdlp.on_call, ytdlp.failing_downloads = None, set()
    proxy[0] = PROXY
    release_waiting_jobs(session, "an EP client connected")
    assert run_youtube() == {job.id: JobState.done}


def test_without_the_relay_jobs_go_direct(
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    proxy: list[str | None],
) -> None:
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }
    job = create_import(session, ImportKind.youtube, SINGLE_VIDEO)
    session.commit()
    assert run_queued(session, job_queue, settings, importers=importers) == {job.id: JobState.done}
    assert ytdlp.proxies == [None, None]


def test_waiting_jobs_can_be_cancelled_and_are_released_when_the_relay_is_off(
    client: TestClient, session: Session, job_queue: InMemoryConnector
) -> None:
    waiting = [create_import(session, ImportKind.youtube, f"{SINGLE_VIDEO}&{n}") for n in (1, 2)]
    for job in waiting:
        job.state = JobState.waiting_for_proxy
    session.commit()
    job_queue.jobs.clear()
    response = client.post(f"/api/imports/{waiting[0].id}/cancel")
    assert response.json()["state"] == "dismissed"
    assert recover_interrupted_jobs(session, relay=True) == []
    assert recover_interrupted_jobs(session, relay=False) == [waiting[1].id]
    session.refresh(waiting[1])
    assert waiting[1].state is JobState.queued
    assert [j["args"]["job_id"] for j in job_queue.jobs.values()] == [str(waiting[1].id)]
