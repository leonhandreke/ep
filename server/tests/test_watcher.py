"""The watcher: baseline, settle period, "already imported or queued", explicit scans."""

import asyncio
import contextlib
import os
import shutil
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlalchemy import Engine
from sqlmodel import Session, select

from ep.jobs import watcher as watcher_module
from ep.jobs.watcher import Watcher, album_folders, last_change, watched_baselines
from ep.models import ImportJob, JobState
from ep.models.base import utcnow
from ep.settings import Settings
from tests.imports import disc_folders_album, run_queued, write_audio

SETTLE = timedelta(seconds=60)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """No settle period for the API's explicit scans (the watcher gets ``SETTLE``)."""
    return settings.model_copy(update={"watch_settle_seconds": 0.0})


@pytest.fixture
def watched_library(music: Path) -> Path:
    """The watched repository, with one album in it from before it was watched."""
    write_audio(music / "Old Artist" / "Old Album" / "1.flac", 1, {"title": "Old", "album": "Old"})
    return music


@pytest.fixture
def watching(session: Session, settings: Settings, watched_library: Path) -> None:
    """The watcher watches the repository from now on (its baseline)."""
    watched_baselines(session, settings)
    session.commit()


@pytest.fixture
def watcher(settings: Settings) -> Watcher:
    return Watcher(settings.model_copy(update={"watch_settle_seconds": SETTLE.total_seconds()}))


def new_album(watched_library: Path, name: str = "New Album") -> Path:
    album = watched_library / "New Artist" / name
    write_audio(album / "1.flac", 1, {"title": "One", "album": name, "artist": "New Artist"})
    write_audio(album / "2.flac", 1, {"title": "Two", "album": name, "artist": "New Artist"})
    return album


def later() -> Any:
    """A time after the settle period of anything written so far."""
    return utcnow() + SETTLE + timedelta(seconds=1)


def queued_inputs(session: Session) -> list[str]:
    return sorted(job.input for job in session.exec(select(ImportJob)).all())


def test_registering_does_not_import_existing_folders(
    session: Session,
    watching: None,
    watcher: Watcher,
    watched_library: Path,
    uri: Callable[[Path], str],
) -> None:
    assert watcher.rescan(session, later()) == []
    album = new_album(watched_library)
    assert watcher.rescan(session, utcnow()) == []  # not settled yet
    [job] = watcher.rescan(session, later())
    assert job.input == uri(album)
    assert watcher.rescan(session, later()) == []  # queued already


def test_changed_folders_are_queued_once_settled(
    session: Session,
    watching: None,
    watcher: Watcher,
    watched_library: Path,
    uri: Callable[[Path], str],
) -> None:
    album = new_album(watched_library)
    watcher.changed(
        {watched_library: "music"},
        [album / "1.flac", album / "2.flac", watched_library / "New Artist"],
    )
    assert set(watcher.dirty) == {album, watched_library / "New Artist"}
    assert watcher.due(session, utcnow()) == []
    assert set(watcher.dirty) == {album, watched_library / "New Artist"}  # still waiting
    jobs = watcher.due(session, later())
    assert [job.input for job in jobs] == [uri(album)]
    assert watcher.dirty == {}
    # A change to an old folder (before the baseline it was not imported) counts.
    old = watched_library / "Old Artist" / "Old Album"
    write_audio(old / "2.flac", 1, {"title": "Old 2", "album": "Old"})
    watcher.changed({watched_library: "music"}, [old / "2.flac"])
    assert [job.input for job in watcher.due(session, later())] == [uri(old)]


def test_imported_and_dismissed_folders_are_left_alone(
    client: TestClient,
    session: Session,
    watching: None,
    watcher: Watcher,
    watched_library: Path,
    job_queue: InMemoryConnector,
    settings: Settings,
    uri: Callable[[Path], str],
) -> None:
    album = new_album(watched_library)
    [job] = watcher.rescan(session, later())
    assert run_queued(session, job_queue, settings) == {job.id: JobState.done}
    session.delete(job)  # even without the job: its files are sources
    session.commit()
    assert watcher.rescan(session, later()) == []

    other = new_album(watched_library, "Other Album")
    [job] = watcher.rescan(session, later())
    assert client.post(f"/api/imports/{job.id}/cancel").status_code == 200
    assert watcher.rescan(session, later()) == []
    # Until the folder changes again.
    write_audio(other / "3.flac", 1, {"title": "Three", "album": "Other Album"})
    assert [j.input for j in watcher.rescan(session, later())] == [uri(other)]
    assert album.is_dir()


def test_disc_folders_belong_to_their_album(watched_library: Path) -> None:
    album = watched_library / "Box"
    write_audio(album / "CD1" / "1.flac", 1)
    write_audio(album / "Disc 2" / "1.flac", 1)
    assert album_folders(watched_library, watched_library) == [
        album,
        watched_library / "Old Artist" / "Old Album",
    ]
    assert last_change(album) >= last_change(album / "CD1")


def test_numbered_disc_folders_are_one_album(
    session: Session,
    watching: None,
    watcher: Watcher,
    watched_library: Path,
    uri: Callable[[Path], str],
) -> None:
    """Disc folders named by a number alone: one job for the album folder above them; a
    numbered folder directly in the repository is an album folder of its own."""
    album = disc_folders_album(watched_library / "Eliane Radigue - Adnos I-III (2002)")
    (album / "cover.jpeg").write_bytes(b"")
    write_audio(watched_library / "7" / "1.flac", 1)
    watcher.changed(
        {watched_library: "music"},
        [album / "2", album / "3" / "01 - adnos iii.flac", album / "cover.jpeg"],
    )
    assert set(watcher.dirty) == {album, album / "2"}
    assert [job.input for job in watcher.due(session, later())] == [uri(album)]
    assert [job.input for job in watcher.rescan(session, later())] == [uri(watched_library / "7")]


def test_explicit_scan_queues_existing_folders(
    client: TestClient,
    session: Session,
    watching: None,
    watched_library: Path,
    uri: Callable[[Path], str],
) -> None:
    old = watched_library / "Old Artist" / "Old Album"
    second = new_album(watched_library)
    response = client.post(
        "/api/repositories/music/scan", json={"uri": uri(watched_library / "Old Artist")}
    )
    assert response.status_code == 200, response.text
    jobs = response.json()
    assert [(j["input"], j["state"], j["kind"], j["repository"]) for j in jobs] == [
        (uri(old), "queued", "folder", "music")
    ]
    jobs = client.post("/api/repositories/music/scan", json={}).json()
    assert [j["input"] for j in jobs] == [uri(second)]
    assert client.post("/api/repositories/music/scan").json() == []  # no body at all
    assert queued_inputs(session) == sorted([uri(old), uri(second)])

    outside = client.post("/api/repositories/music/scan", json={"uri": "ep://audio/"})
    assert outside.status_code == 422
    assert outside.json()["detail"][0]["msg"] == "not inside the repository"
    assert client.post("/api/repositories/nowhere/scan").status_code == 404


def test_unwatched_repositories_are_not_scanned(
    session: Session, settings: Settings, watched_library: Path
) -> None:
    unwatched = settings.model_copy(deep=True)
    unwatched.repositories["music"] = unwatched.repositories["music"].model_copy(
        update={"watched": False}
    )
    watcher = Watcher(unwatched)
    new_album(watched_library)
    assert watcher.rescan(session, later()) == []
    assert watcher.roots() == {}


def test_folder_moved_in_with_old_times_counts_as_new(
    session: Session,
    watching: None,
    watcher: Watcher,
    watched_library: Path,
    tmp_path: Path,
    uri: Callable[[Path], str],
) -> None:
    """``mv``/``cp -p`` keep the files' mtimes; the ctime moves (as through the macOS
    bind mount), so the folder is still newer than the baseline."""
    staging = tmp_path / "Downloads" / "Moved Album"
    write_audio(staging / "1.flac", 1, {"title": "One", "album": "Moved"})
    for path in (staging / "1.flac", staging):
        os.utime(path, (946684800, 946684800))  # 2000-01-01
    moved = watched_library / "Moved Album"
    staging.rename(moved)
    assert [job.input for job in watcher.rescan(session, later())] == [uri(moved)]


def test_missing_watched_repository_is_skipped(
    session: Session, watching: None, watcher: Watcher, watched_library: Path
) -> None:
    shutil.rmtree(watched_library)
    assert watcher.rescan(session, later()) == []
    assert watcher.due(session, later()) == []


def test_file_system_events_queue_new_folders(
    session: Session,
    watching: None,
    settings: Settings,
    watched_library: Path,
    uri: Callable[[Path], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The running watcher queues a new album from file system events, without polls or
    rescans (both an hour apart; the one rescan is at the start, before the album)."""
    monkeypatch.setattr(watcher_module, "TICK_SECONDS", 0.2)
    watcher = Watcher(
        settings.model_copy(
            update={
                "watch_polling": False,
                "watch_poll_seconds": 3600.0,
                "watch_rescan_seconds": 3600.0,
            }
        )
    )
    # The watcher's sessions join the test's transaction (rolled back afterwards).
    bind = cast(Engine, session.connection())

    async def watch() -> list[str]:
        task = asyncio.create_task(watcher.run(bind))
        try:
            await asyncio.sleep(1.0)  # watching, first rescan done
            album = await asyncio.to_thread(new_album, watched_library)
            for _ in range(100):
                await asyncio.sleep(0.1)
                if inputs := await asyncio.to_thread(queued_inputs, session):
                    return [uri(album), *inputs]
            return [uri(album)]
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    album_uri, *inputs = asyncio.run(watch())
    assert inputs == [album_uri]
