from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.jobs.queue import create_import
from ep.models import ImportKind, RepositoryState
from ep.models.base import utcnow
from tests.helpers import TIMESTAMP


def test_repositories(client: TestClient, session: Session, music: Path) -> None:
    listed = client.get("/api/repositories").json()
    assert [(r["name"], r["uri"], r["managed"], r["watched"]) for r in listed] == [
        ("audio", "ep://audio/", False, False),
        ("library", "ep://library/", True, False),
        ("music", "ep://music/", False, True),
    ]
    assert {(r["status"], r["baseline_at"], r["last_import_at"]) for r in listed} == {
        ("idle", None, None)
    }
    session.add(RepositoryState(name="music", baseline_at=utcnow()))
    (music / "Album").mkdir()
    job = create_import(session, ImportKind.folder, "ep://music/Album")
    job.repository = "music"
    session.commit()
    music_read = client.get("/api/repositories/music").json()
    assert music_read["status"] == "importing"
    assert TIMESTAMP.match(music_read["last_import_at"])
    assert TIMESTAMP.match(music_read["baseline_at"])
    [summary] = client.get("/api/imports").json()
    assert (summary["repository"], summary["input"]) == ("music", "ep://music/Album")
    assert client.get("/api/imports/summary").json()["watching"] == 1
    assert client.get("/api/repositories/nowhere").status_code == 404
