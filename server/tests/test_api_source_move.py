"""``POST /sources/{id}/move``: a managed file moves to where an import would put it now
(``ep.relocate``)."""

import shutil
import unicodedata
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session, select

from ep.importers.framework import Importer
from ep.importers.youtube import YouTubeImporter
from ep.models import ImportJob, ImportKind, JobState, Source, SourceKind
from ep.repositories import local_path
from ep.settings import Settings
from tests.fakes import SINGLE_VIDEO, FakeYtDlp, web_transport
from tests.helpers import (
    credit,
    make_artist,
    make_recording,
    make_release_group,
    make_source,
    make_track,
    post,
)
from tests.imports import count, run_queued


def move(client: TestClient, source: dict[str, Any], **params: Any) -> Any:
    return client.post(f"/api/sources/{source['id']}/move", params=params)


def moved(client: TestClient, source: dict[str, Any], **params: Any) -> dict[str, Any]:
    response = move(client, source, **params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def managed_file(
    client: TestClient, library_dir: Path, audio_dir: Path
) -> Callable[..., dict[str, Any]]:
    """A ``managed`` file source at ``relative`` in the library (a copy of a fixture)."""

    def managed_file(relative: str, fixture: str = "album.flac", **fields: Any) -> dict[str, Any]:
        path = library_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(audio_dir / fixture, path)
        source = make_source(client, "file", uri=str(path), **fields)
        response = client.patch(f"/api/sources/{source['id']}", json={"managed": True})
        assert response.status_code == 200, response.text
        return response.json()

    return managed_file


def test_youtube_download_follows_the_catalogue(
    client: TestClient,
    session: Session,
    settings: Settings,
    library_dir: Path,
    job_queue: InMemoryConnector,
    ytdlp: FakeYtDlp,
) -> None:
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }
    job = post(client, "/api/imports", {"kind": "youtube", "input": SINGLE_VIDEO})
    assert run_queued(session, job_queue, settings, importers=importers) == {
        uuid.UUID(job["id"]): JobState.done
    }
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    source = {"id": str(file.id)}
    old_uri, old_path = file.uri or "", library_dir / "aedis" / "salt echoes.opus"
    assert local_path(old_uri, settings) == old_path
    content = old_path.read_bytes()

    # As imported: in place.
    result = moved(client, source)
    assert (result["moved"], result["new_uri"]) == (False, old_uri)

    # The recording is put on an album of another artist, as track 3 under its own title.
    artist = make_artist(client, "Salt / Echo")
    album = make_release_group(client, artist, "Tides: Live")
    recording_id = str(file.recording_id)
    make_track(client, album, {"id": recording_id}, position=3, title="salt echoes (live)")
    expected = "ep://library/Salt%20_%20Echo/Tides%3A%20Live/03%20salt%20echoes%20%28live%29.opus"

    preview = moved(client, source, dry_run=True)
    assert (preview["old_uri"], preview["new_uri"], preview["moved"]) == (old_uri, expected, False)
    assert preview["source"]["uri"] == old_uri and old_path.is_file()

    result = moved(client, source)
    assert (result["new_uri"], result["moved"], result["warnings"]) == (expected, True, [])
    assert result["import_job_ids"] == [job["id"]]
    assert result["source"]["uri"] == expected
    new_path = library_dir / "Salt _ Echo" / "Tides: Live" / "03 salt echoes (live).opus"
    assert new_path.read_bytes() == content
    assert not old_path.exists() and not (library_dir / "aedis").exists()
    assert library_dir.is_dir()  # the repository's root stays, empty or not

    # Everything that named the file names its new place.
    session.expire_all()
    assert session.exec(select(Source.uri).where(Source.id == file.id)).one() == expected
    proposal = session.exec(select(ImportJob.proposal).where(ImportJob.id == job["id"])).one()
    assert [medium["path"] for medium in (proposal or {})["media"]] == [expected]
    stream = client.get(f"/api/sources/{file.id}/stream")
    assert stream.status_code == 200 and stream.content == content
    # A retried job finds the source where it is now: nothing new.
    sources = count(session, Source)
    assert client.post(f"/api/imports/{job['id']}/retry").status_code == 200
    run_queued(session, job_queue, settings, importers=importers)
    assert count(session, Source) == sources

    # Moving again: in place.
    again = moved(client, source)
    assert (again["moved"], again["new_uri"]) == (False, expected)


def test_track_and_single_file_album_paths(
    client: TestClient, managed_file: Callable[..., dict[str, Any]], library_dir: Path
) -> None:
    nina, bob = make_artist(client), make_artist(client, "Bob")
    album = post(
        client,
        "/api/release-groups",
        {"title": "Live/Studio", "artist_credit": credit(nina, bob, join=" & ")},
    )
    first = make_recording(client, nina, "Intro")
    second = make_recording(client, nina, "Sinnerman")
    make_track(client, album, first, position=1)
    make_track(client, album, second, position=4, disc=2)

    # A track on an album with several discs: D-NN, the recording's title.
    track_file = managed_file("x/track.flac", recording_id=second["id"])
    result = moved(client, track_file, dry_run=True)
    assert (
        result["new_uri"]
        == "ep://library/Nina%20Simone%20%26%20Bob/Live_Studio/2-04%20Sinnerman.flac"
    )

    # A single-file album: its slices play the album's recordings.
    whole = managed_file("y/whole.flac")
    for start, recording in ((0, first), (1000, second)):
        make_source(
            client, "slice", parent_id=whole["id"], start_ms=start, recording_id=recording["id"]
        )
    result = moved(client, whole)
    assert (
        result["new_uri"] == "ep://library/Nina%20Simone%20%26%20Bob/Live_Studio/Live_Studio.flac"
    )
    assert (library_dir / "Nina Simone & Bob" / "Live_Studio" / "Live_Studio.flac").is_file()
    assert not (library_dir / "y").exists()
    # Slices refer to their file by id: they play the new place.
    sources = [s["source"] for s in client.get(f"/api/recordings/{second['id']}/sources").json()]
    [piece] = [s for s in sources if s["kind"] == "slice"]
    assert piece["parent_id"] == whole["id"]
    assert piece["playback"]["file_source_id"] == whole["id"]
    assert client.get(f"/api/sources/{piece['id']}/stream").status_code == 200

    # A recording on no release group: Artist/Title, names kept byte for byte (NFD stays NFD).
    title = unicodedata.normalize("NFD", "Café")
    loose = managed_file("z/loose.flac", recording_id=make_recording(client, nina, title)["id"])
    result = moved(client, loose, dry_run=True)
    assert result["new_uri"] == "ep://library/Nina%20Simone/Cafe%CC%81.flac"


def test_choosing_the_release_group(
    client: TestClient, managed_file: Callable[..., dict[str, Any]], library_dir: Path
) -> None:
    nina = make_artist(client)
    recording = make_recording(client, nina)
    album, compilation = make_release_group(client, nina), make_release_group(client, nina, "Best")
    make_track(client, album, recording, position=2)
    make_track(client, compilation, recording, position=7)
    file = managed_file("x/file.flac", recording_id=recording["id"])

    response = move(client, file)
    assert response.status_code == 409 and "several release groups" in response.json()["detail"]
    result = moved(client, file, release_group_id=compilation["id"], dry_run=True)
    assert result["new_uri"] == "ep://library/Nina%20Simone/Best/07%20Sinnerman.flac"

    other = make_release_group(client, nina, "Other")
    for release_group_id in (other["id"], str(uuid.uuid4())):
        response = move(client, file, release_group_id=release_group_id)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["query", "release_group_id"]
    assert (library_dir / "x" / "file.flac").is_file()


def test_refused_moves_change_nothing(
    client: TestClient,
    managed_file: Callable[..., dict[str, Any]],
    library_dir: Path,
    audio_dir: Path,
) -> None:
    nina = make_artist(client)
    recording = make_recording(client, nina)

    def refused(source: dict[str, Any], detail: str) -> None:
        response = move(client, source)
        assert response.status_code == 409, response.text
        assert detail in response.json()["detail"]

    # Not managed (files in watched repositories are read-only), or not in the managed
    # repository even if flagged so.
    unmanaged = make_source(
        client, "file", uri=str(audio_dir / "album.flac"), recording_id=recording["id"]
    )
    refused(unmanaged, "not managed")
    elsewhere = client.patch(f"/api/sources/{unmanaged['id']}", json={"managed": True}).json()
    refused(elsewhere, "not in the managed repository")
    refused(make_source(client, "youtube", uri="https://y.example/v"), "only a file source")

    # Nothing to place it by.
    plain = managed_file("a/plain.flac")
    refused(plain, "plays no recording")

    # Not there.
    gone = managed_file("a/gone.flac", recording_id=make_recording(client, nina, "Gone")["id"])
    (library_dir / "a" / "gone.flac").unlink()
    refused(gone, "no file at")

    # The target exists on disk: never replaced.
    file = managed_file("a/file.flac", recording_id=recording["id"])
    target = library_dir / "Nina Simone" / "Sinnerman.flac"
    target.parent.mkdir()
    target.write_bytes(b"other")
    refused(file, "the target exists already: ep://library/Nina%20Simone/Sinnerman.flac")
    assert target.read_bytes() == b"other" and (library_dir / "a" / "file.flac").is_file()
    assert client.get(f"/api/sources/{file['id']}").json()["uri"] == file["uri"]

    # ... or as another source's URI (a file that went missing).
    target.unlink()
    target.parent.rmdir()
    make_source(client, "youtube", uri="ep://library/Nina%20Simone/Sinnerman.flac")
    refused(file, "another source has the target's URI")
    assert not target.parent.exists()


def test_a_numbered_import_is_in_place(
    client: TestClient, managed_file: Callable[..., dict[str, Any]]
) -> None:
    nina = make_artist(client)
    recording = make_recording(client, nina)
    managed_file("Nina Simone/Sinnerman.flac")
    second = managed_file("Nina Simone/Sinnerman (2).flac", recording_id=recording["id"])
    result = moved(client, second)
    assert (result["moved"], result["new_uri"]) == (False, second["uri"])


def test_a_failed_commit_keeps_the_old_file(
    client: TestClient,
    session: Session,
    managed_file: Callable[..., dict[str, Any]],
    library_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = make_recording(client, make_artist(client))
    file = managed_file("a/b/file.flac", recording_id=recording["id"])

    def fail() -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(session, "commit", fail)
    with pytest.raises(RuntimeError, match="database gone"):
        move(client, file)
    monkeypatch.undo()
    assert (library_dir / "a" / "b" / "file.flac").is_file()
    assert not (library_dir / "Nina Simone").exists()  # the copy and its directories
    session.expire_all()
    assert session.exec(select(Source.uri).where(Source.id == file["id"])).one() == file["uri"]


def test_a_failed_copy_changes_nothing(
    client: TestClient,
    managed_file: Callable[..., dict[str, Any]],
    library_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = make_recording(client, make_artist(client))
    file = managed_file("a/file.flac", recording_id=recording["id"])

    def fail(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("ep.relocate.shutil.copyfileobj", fail)
    response = move(client, file)
    assert response.status_code == 409 and "disk full" in response.json()["detail"]
    assert (library_dir / "a" / "file.flac").is_file()
    assert not (library_dir / "Nina Simone").exists()
    assert client.get(f"/api/sources/{file['id']}").json()["uri"] == file["uri"]


def test_an_old_file_left_behind_is_reported(
    client: TestClient,
    managed_file: Callable[..., dict[str, Any]],
    library_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = make_recording(client, make_artist(client))
    file = managed_file("a/file.flac", recording_id=recording["id"])
    old = library_dir / "a" / "file.flac"
    unlink = Path.unlink

    def stuck(path: Path, missing_ok: bool = False) -> None:
        if path == old:
            raise PermissionError("busy")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck)
    result = moved(client, file)
    monkeypatch.undo()
    assert result["moved"] is True
    assert result["new_uri"] == "ep://library/Nina%20Simone/Sinnerman.flac"
    assert result["source"]["uri"] == result["new_uri"]
    [warning] = result["warnings"]
    assert "could not be removed" in warning and "busy" in warning
    assert old.is_file() and (library_dir / "Nina Simone" / "Sinnerman.flac").is_file()
