"""Helpers for import tests: generated album folders and running queued jobs."""

import json
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session, SQLModel, func, select

from ep.importers.folder import FolderImporter
from ep.importers.framework import Importer, run_job
from ep.jobs.queue import RUN_IMPORT
from ep.jobs.tasks import IMPORTERS
from ep.metadata.popularity import NO_POPULARITY, Popularity
from ep.models import ImportKind, JobState, RadioEpisodeTrack
from ep.settings import Settings
from tests.fakes import NTS, NTS_EPISODE, NTS_EPISODE_API, ffmpeg_output, web_transport
from tests.helpers import file_uri
from tests.mock_musicbrainz import MockMusicBrainz

# The worker's importers, but no folder import fetches from the real Cover Art Archive.
TEST_IMPORTERS: dict[ImportKind, Importer] = {
    **IMPORTERS,
    ImportKind.folder: FolderImporter(web_transport()),
}


def write_audio(
    path: Path,
    seconds: float,
    tags: Mapping[str, str | int] | None = None,
    cover: Path | None = None,
) -> Path:
    """A silent FLAC (or another format, by extension) of ``seconds`` with these tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    args: list[str | Path] = ["-f", "lavfi", "-i", f"anullsrc=r=8000:cl=mono:d={seconds}"]
    if cover is not None:
        args += ["-i", cover, "-map", "0:a", "-map", "1:v", "-c:v", "copy"]
        args += ["-disposition:v", "attached_pic"]
    for key, value in (tags or {}).items():
        args += ["-metadata", f"{key}={value}"]
    return ffmpeg_output(path, *args)


ADNOS_CD_TITLES = (
    "Adnos i - iii (cd1)(flac)",
    "Adnos i - iii(cd2)(flac)",
    "Adnos i - iii (cd3)(flac)",
)


def disc_folders_album(album: Path) -> Path:
    """An album of three discs in folders "1", "2" and "3", one untagged file each with a
    cue sheet (as EAC writes them) and a rip log; the artwork in the album folder is for
    the test to add. Disc ``n`` is ``n + 1`` seconds long."""
    numerals = ("i", "ii", "iii")
    for disc, (numeral, title) in enumerate(zip(numerals, ADNOS_CD_TITLES, strict=True), 1):
        folder = album / str(disc)
        write_audio(folder / f"01 - adnos {numeral}.flac", disc + 1)
        (folder / f"adnos i - iii (cd{disc})(flac).cue").write_text(
            f'REM DATE 2002\nPERFORMER "Radigue, Eliane"\nTITLE "{title}"\n'
            f'FILE "01 - adnos {numeral}.wav" WAVE\n'
            f'  TRACK 01 AUDIO\n    TITLE "adnos {numeral}"\n    INDEX 01 00:00:00\n',
            encoding="utf-8",
        )
        (folder / f"radigue, eliane - adnos i - iii (cd{disc})(flac).log").write_text("EAC log")
    return album


def run_queued(
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    musicbrainz: MockMusicBrainz | None = None,
    importers: dict[ImportKind, Importer] = TEST_IMPORTERS,
    popularity: Popularity = NO_POPULARITY,
) -> dict[uuid.UUID, JobState | None]:
    """Run every queued "run import" job, as the worker would, until none is left."""
    musicbrainz = musicbrainz or MockMusicBrainz()
    states: dict[uuid.UUID, JobState | None] = {}
    while todo := [job for job in job_queue.jobs.values() if job["status"] == "todo"]:
        for row in todo:
            assert row["task_name"] == RUN_IMPORT
            del job_queue.jobs[row["id"]]
            job_id = uuid.UUID(row["args"]["job_id"])
            states[job_id] = run_job(
                session, job_id, importers, musicbrainz, settings, popularity=popularity
            )
    return states


def post_import(client: TestClient, path: Path) -> dict[str, Any]:
    """Import a folder (a path in one of the test's repositories)."""
    response = client.post("/api/imports", json={"kind": "folder", "input": file_uri(client, path)})
    assert response.status_code == 201, response.text
    return response.json()


def get_job(client: TestClient, job_id: str) -> dict[str, Any]:
    response = client.get(f"/api/imports/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()


def review(client: TestClient, job_id: str, *answers: dict[str, Any]) -> dict[str, Any]:
    response = client.post(f"/api/imports/{job_id}/review", json={"answers": list(answers)})
    assert response.status_code == 200, response.text
    return response.json()


ENTRIES = 32


EVANGELINE_ISRC = "GBF089390057"


LIMBO_POSITION = 18


def count(session: Session, model: type[SQLModel]) -> int:
    return session.exec(select(func.count()).select_from(model)).one()


def start(client: TestClient, url: str = NTS_EPISODE + "?utm_source=x") -> dict[str, Any]:
    response = client.post("/api/imports", json={"kind": "nts", "input": url})
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["input"] == NTS_EPISODE
    return job


def episode_tracks(session: Session) -> dict[int, RadioEpisodeTrack]:
    rows = session.exec(select(RadioEpisodeTrack)).all()
    return {row.position: row for row in rows}


def _episode_data() -> dict[str, Any]:
    return json.loads((NTS / "episode_early-bird-show-w-pam-12th-november-2026.json").read_bytes())


def _serve(responses: dict[str, httpx2.Response], data: dict[str, Any]) -> None:
    tracklist = data["embeds"]["tracklist"]
    tracklist["metadata"]["resultset"]["count"] = len(tracklist["results"])
    responses[NTS_EPISODE_API] = httpx2.Response(200, content=json.dumps(data).encode())
