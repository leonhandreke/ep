"""Test setup: a real Postgres database, migrated with Alembic.

The test database (default: ``ep_test`` on the same server as EP_DATABASE_URL,
override with EP_TEST_DATABASE_URL) is dropped and recreated once per test
session, then migrated to head. Each test runs inside a transaction that is
rolled back afterwards, so tests do not see each other's data.
"""

import base64
import os
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from mutagen.flac import Picture
from mutagen.oggopus import OggOpus
from procrastinate.testing import InMemoryConnector
from sqlalchemy import Engine, create_engine, make_url, text
from sqlmodel import Session

from ep.api.deps import get_listenbrainz
from ep.db import get_session
from ep.importers.framework import Importer
from ep.importers.mixcloud import MixcloudImporter
from ep.importers.nts import NtsImporter
from ep.jobs.queue import defer_app
from ep.main import app
from ep.metadata import web
from ep.models import ImportKind, JobState
from ep.repositories import Repository, uri_of
from ep.settings import Settings, get_settings
from tests.fakes import FakeYtDlp, mixcloud_transport, nts_transport
from tests.helpers import make_artist, make_recording, make_release_group, make_track, post
from tests.imports import EVANGELINE_ISRC, run_queued

SERVER_DIR = Path(__file__).resolve().parent.parent


def _test_database_url() -> str:
    if url := os.environ.get("EP_TEST_DATABASE_URL"):
        return url
    return (
        make_url(get_settings().database_url)
        .set(database="ep_test")
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = make_url(_test_database_url())
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()

    config = Config(toml_file=SERVER_DIR / "pyproject.toml")
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(config, "head")

    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()


@pytest.fixture(autouse=True)
def web_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Retries of web requests (``ep.metadata.web``) do not sleep: the waits are
    recorded here."""
    sleeps: list[float] = []
    monkeypatch.setattr(web, "sleep", sleeps.append)
    return sleeps


@pytest.fixture(autouse=True)
def job_queue() -> Iterator[InMemoryConnector]:
    """The job queue in memory: jobs deferred in a test are in ``job_queue.jobs``; tests
    run them with ``ep.importers.framework.run_job`` (see ``tests.imports``)."""
    connector = InMemoryConnector()
    with defer_app.replace_connector(connector):
        yield connector


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    """The managed library for a test: an empty temp dir (never ~/Music/ep-Library)."""
    path = tmp_path / "library"
    path.mkdir()
    return path


@pytest.fixture
def settings(library_dir: Path, audio_dir: Path, tmp_path: Path) -> Settings:
    """Repositories: ``library`` (managed), ``audio`` (the generated audio) and
    ``music`` (``tmp_path / "music"``, watched: for folders a test builds), nothing else
    in the temp dirs."""
    music = tmp_path / "music"
    music.mkdir()
    return Settings(
        repositories={
            "library": Repository(path=library_dir, managed=True),
            "audio": Repository(path=audio_dir),
            "music": Repository(path=music, watched=True),
        }
    )


@pytest.fixture
def music(settings: Settings) -> Path:
    """The ``music`` repository's directory (empty: for folders a test builds)."""
    return settings.repositories["music"].path


@pytest.fixture
def uri(settings: Settings) -> Callable[[Path], str]:
    """The ``ep://`` URI of a path in one of the test's repositories."""
    return lambda path: uri_of(path, settings)


@pytest.fixture
def client(session: Session, settings: Settings) -> Iterator[TestClient]:
    def request_session() -> Iterator[Session]:
        # Like a per-request session: a failed request leaves nothing pending behind.
        try:
            yield session
        except Exception:
            session.rollback()
            raise

    app.dependency_overrides[get_session] = request_session
    app.dependency_overrides[get_settings] = lambda: settings
    # No ListenBrainz: orders as without popularity (``MockListenBrainz`` where a test
    # asks for it).
    app.dependency_overrides[get_listenbrainz] = lambda: None
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


# Audio fixtures, generated with ffmpeg once per test session.

MB_RECORDING_ID = "8f3471b5-7e6a-48da-86a9-c1c07a0f47ae"
MB_RELEASE_ID = "1e6b3e9a-4e0e-4b9d-9c5d-2b2f0b1c4d5e"
MB_RELEASE_GROUP_ID = "7c3218d7-75e0-4e8c-971f-f097b6c308c5"
MB_ARTIST_IDS = ["dd4f0e2d-5c3e-4a8f-a0d4-17b6d7a9c1e1", "a1a2a3a4-b1b2-c1c2-d1d2-e1e2e3e4e5e6"]


def _ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture(scope="session")
def audio_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Small generated audio files: a fully tagged FLAC with a cover, an MP3, an M4A, an
    Ogg Opus, a WebM/Opus."""
    directory = tmp_path_factory.mktemp("audio")
    cover = directory / "cover.png"
    _ffmpeg("-f", "lavfi", "-i", "color=c=red:s=8x8", "-frames:v", "1", cover)
    with_cover = ("-i", cover, "-map", "0:a", "-map", "1:v", "-c:v", "copy")
    with_cover += ("-disposition:v", "attached_pic")

    def sine(seconds: int) -> tuple[str, ...]:
        return ("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}")

    _ffmpeg(
        *sine(6),
        *with_cover,
        *("-metadata", "title=Sinnerman", "-metadata", "artist=Nina Simone"),
        *("-metadata", "ALBUMARTIST=Nina Simone", "-metadata", "album=Pastel Blues"),
        *("-metadata", "TRACKNUMBER=3/12", "-metadata", "DISCNUMBER=1"),
        *("-metadata", "DISCTOTAL=2", "-metadata", "date=1965-10"),
        *("-metadata", "ISRC=USPR36500123"),
        *("-metadata", f"MUSICBRAINZ_TRACKID={MB_RECORDING_ID}"),
        *("-metadata", f"MUSICBRAINZ_ALBUMID={MB_RELEASE_ID}"),
        *("-metadata", f"MUSICBRAINZ_RELEASEGROUPID={MB_RELEASE_GROUP_ID}"),
        *("-metadata", f"MUSICBRAINZ_ARTISTID={'; '.join(MB_ARTIST_IDS)}"),
        directory / "album.flac",
    )
    _ffmpeg(
        *sine(3),
        *with_cover,
        *("-id3v2_version", "4", "-metadata", "title=Feeling Good", "-metadata", "track=2"),
        directory / "song.mp3",
    )
    _ffmpeg(*sine(2), "-c:a", "aac", "-metadata", "title=Lilac Wine", directory / "song.m4a")
    opus = ("-c:a", "libopus", "-metadata", "title=Ne me quitte pas")
    _ffmpeg(*sine(2), *opus, directory / "song.opus")
    _ffmpeg(*sine(2), "-c:a", "libopus", directory / "song.webm")
    # Ogg covers are base64 FLAC picture blocks in a comment (only the fixture is written).
    picture = Picture()
    picture.type, picture.mime, picture.data = 3, "image/png", cover.read_bytes()
    opus_file = OggOpus(directory / "song.opus")
    opus_file["metadata_block_picture"] = [base64.b64encode(picture.write()).decode()]
    opus_file.save()
    (directory / "notes.txt").write_text("not audio")
    return directory


@pytest.fixture
def ytdlp() -> FakeYtDlp:
    return FakeYtDlp()


@pytest.fixture
def responses() -> dict[str, httpx2.Response]:
    """NTS API responses that replace the fixtures, by URL."""
    return {}


@pytest.fixture
def run(session: Session, job_queue: InMemoryConnector, settings: Settings) -> Any:
    """Runs the queued import jobs with the test importers (``tests.imports.run_queued``)."""

    def run() -> dict[uuid.UUID, JobState | None]:
        return run_queued(session, job_queue, settings)

    return run


@pytest.fixture
def run_nts(
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    responses: dict[str, httpx2.Response],
) -> Any:
    """Runs the queued import jobs with the NTS importer on the saved NTS responses
    (``responses`` replacing some) and fake downloads (``ytdlp``)."""
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }

    def run_nts() -> dict[uuid.UUID, JobState | None]:
        return run_queued(session, job_queue, settings, importers=importers)

    return run_nts


@pytest.fixture
def run_mixcloud(
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    responses: dict[str, httpx2.Response],
) -> Any:
    """Runs the queued import jobs with the Mixcloud importer on the saved Mixcloud
    responses (``responses`` replacing some, ``tests.fakes.mixcloud_transport``) and fake
    downloads (``ytdlp``)."""
    importers: dict[ImportKind, Importer] = {
        ImportKind.mixcloud: MixcloudImporter(ytdlp, mixcloud_transport(responses=responses))
    }

    def run_mixcloud() -> dict[uuid.UUID, JobState | None]:
        return run_queued(session, job_queue, settings, importers=importers)

    return run_mixcloud


@pytest.fixture
def library(client: TestClient, audio_dir: Path) -> dict[str, Any]:
    """What the library has before the import: "Evangeline" on a Cocteau Twins album
    (with its ISRC, and a file), "Ruth Marie" as a loose recording with a YouTube file,
    and two recordings "Limbo" by YMO that are equally good matches."""
    cocteau = make_artist(client, "Cocteau Twins")
    album = make_release_group(client, cocteau, "Four-Calendar Café")
    evangeline = make_recording(client, cocteau, "Evangeline", length_ms=262000)
    make_track(client, album, evangeline, 1)
    post(
        client,
        f"/api/recordings/{evangeline['id']}/external-ids",
        {"scheme": "isrc", "value": EVANGELINE_ISRC},
    )
    album_file = post(
        client,
        "/api/sources",
        {"kind": "file", "uri": "ep://audio/album.flac", "recording_id": evangeline["id"]},
    )
    kozelek = make_artist(client, "Mark Kozelek")
    ruth = make_recording(client, kozelek, "Ruth Marie", length_ms=365000)
    link = post(
        client, "/api/sources", {"kind": "youtube", "uri": "https://www.youtube.com/watch?v=r"}
    )
    post(
        client,
        "/api/sources",
        {
            "kind": "file",
            "uri": "ep://audio/song.mp3",
            "parent_id": link["id"],
            "recording_id": ruth["id"],
        },
    )
    ymo = make_artist(client, "YMO")
    limbos = [make_recording(client, ymo, "Limbo", length_ms=length) for length in (240000, 300000)]
    return {
        "evangeline": evangeline,
        "album_file": album_file,
        "ruth": ruth,
        "kozelek": kozelek,
        "cocteau": cocteau,
        "limbos": limbos,
    }
