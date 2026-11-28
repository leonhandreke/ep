import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.jobs.queue import create_import
from ep.models import ImportKind
from ep.settings import Settings
from tests.helpers import TIMESTAMP


def test_watch_dir_status(client: TestClient, session: Session, settings: Settings) -> None:
    music = settings.media_roots[2]
    watch = client.post("/watch-dirs", json={"path": str(music)}).json()
    assert (watch["status"], watch["last_import_at"], watch["host_path"]) == (
        "idle",
        None,
        str(music),
    )
    (music / "Album").mkdir()
    job = create_import(session, ImportKind.folder, str(music / "Album"))
    job.watch_dir_id = uuid.UUID(watch["id"])
    session.commit()
    [listed] = client.get("/watch-dirs").json()
    assert listed["status"] == "importing"
    assert TIMESTAMP.match(listed["last_import_at"])
    paused = client.patch(f"/watch-dirs/{watch['id']}", json={"enabled": False}).json()
    assert paused["status"] == "paused"
    [summary] = client.get("/imports").json()
    assert summary["watch_dir_id"] == watch["id"]
    assert summary["input_host_path"] == str(music / "Album")
