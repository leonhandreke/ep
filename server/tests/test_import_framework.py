"""The shared import framework: state machine, review round trip, issues, apply.

A fake importer stands in for the real ones: it returns a fixed proposal, so these tests
exercise matching, review, downloads and applying independently of any input format.
"""

import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from procrastinate import SyncPsycopgConnector
from procrastinate.testing import InMemoryConnector
from sqlalchemy import text
from sqlmodel import Session, col, select

from ep.importers.framework import (
    Applied,
    DownloadError,
    Importer,
    ImportFailed,
    JobCancelled,
    JobContext,
    discard_stale_work,
    job_work_dir,
)
from ep.importers.proposal import (
    EmbeddedCover,
    ExistingTarget,
    IncomingArtist,
    IncomingCreditPart,
    IncomingMedium,
    IncomingRelease,
    IncomingTrack,
    Origin,
    Proposal,
    Target,
)
from ep.jobs.queue import create_import, defer_app
from ep.jobs.tasks import recover_interrupted_jobs, run_import_job
from ep.metadata.musicbrainz import (
    MBRelease,
    MusicBrainz,
    MusicBrainzUnavailable,
)
from ep.models import (
    Artist,
    ImportJob,
    ImportKind,
    JobState,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
)
from ep.models.base import utcnow
from ep.settings import Settings
from tests.helpers import make_artist
from tests.imports import count, get_job, review, run_queued
from tests.mock_musicbrainz import MockMusicBrainz


class FakeImporter(Importer):
    """Proposes "Pastel Blues" by Nina Simone: two tracks, one file each."""

    kind = ImportKind.youtube

    def __init__(self, audio_dir: Path) -> None:
        self.audio_dir = audio_dir
        self.fail: Exception | None = None
        self.download_failures = 0
        self.pending_download = False
        self.recording_target: Target | None = None
        self.builds = 0
        self.downloads = 0
        self.found_partial = False
        self.fail_apply = False
        self.applied: Applied | None = None

    def build(self, ctx: JobContext) -> Proposal:
        self.builds += 1
        if self.fail is not None:
            raise self.fail
        credit = [IncomingCreditPart(artist_key="nina", credited_name="Nina Simone")]
        media = [
            IncomingMedium(
                key="one", path=ctx.uri_of(self.audio_dir / "album.flac"), sha256="0" * 64
            ),
            IncomingMedium(key="two", path=ctx.uri_of(self.audio_dir / "song.mp3")),
        ]
        if self.pending_download:
            media[1] = IncomingMedium(
                key="two",
                path=None,
                download=True,
                managed=True,
                origin=Origin(kind=SourceKind.youtube, uri="https://youtu.be/feeling-good"),
            )
        tracks = [
            IncomingTrack(key="t1", medium_key="one", position=1, title="Sinnerman", credit=credit),
            IncomingTrack(
                key="t2",
                medium_key="two",
                position=2,
                title="Feeling Good",
                credit=credit,
                isrcs=["US-PR3-65-00001"],
            ),
        ]
        if self.recording_target is not None:
            tracks[0].target = self.recording_target
        return Proposal(
            media=media,
            artists=[IncomingArtist(key="nina", name="Nina Simone")],
            releases=[
                IncomingRelease(
                    key="rg",
                    title="Pastel Blues",
                    credit=credit,
                    tracks=tracks,
                    cover=EmbeddedCover(medium_key="one"),
                )
            ],
        )

    def apply(self, ctx: JobContext, proposal: Proposal, applied: Applied) -> None:
        self.applied = applied
        if self.fail_apply:
            raise RuntimeError("radio tables are full")

    def download(self, ctx: JobContext, medium: IncomingMedium, directory: Path) -> Path:
        self.downloads += 1
        self.found_partial = (directory / "song.mp3.part").exists()
        (directory / "song.mp3.part").write_bytes(b"partial")
        if self.download_failures:
            self.download_failures -= 1
            raise DownloadError("HTTP 403")
        file = directory / "song.mp3"
        shutil.copyfile(self.audio_dir / "song.mp3", file)
        (directory / "song.mp3.part").unlink()
        return file


@pytest.fixture
def fake(audio_dir: Path) -> FakeImporter:
    return FakeImporter(audio_dir)


@pytest.fixture
def run_fake(
    session: Session, job_queue: InMemoryConnector, settings: Settings, fake: FakeImporter
) -> Any:
    def run_fake() -> dict[uuid.UUID, JobState | None]:
        return run_queued(session, job_queue, settings, importers={ImportKind.youtube: fake})

    return run_fake


@pytest.fixture
def job(session: Session) -> ImportJob:
    job = create_import(session, ImportKind.youtube, "https://example.com/pastel-blues")
    session.commit()
    return job


def test_confident_job_applies_directly(
    client: TestClient,
    session: Session,
    job: ImportJob,
    run_fake: Any,
    job_queue: InMemoryConnector,
) -> None:
    assert [j["args"] for j in job_queue.jobs.values()] == [{"job_id": str(job.id)}]
    assert run_fake() == {job.id: JobState.done}

    read = get_job(client, str(job.id))
    assert read["state"] == "done"
    assert read["actions"] == ["retry"]
    assert read["open_issues"] == 0
    assert read["progress"]["stage"] is None
    messages = [entry["message"] for entry in read["log"]]
    assert messages[0] == "started"
    assert messages[-1] == (
        "done, created: artist 1, release_group 1, recording 2, track 2, source 2, external_id 1"
    )
    proposal = read["proposal"]
    assert proposal["artists"][0]["target"]["kind"] == "new"
    assert proposal["releases"][0]["target"]["kind"] == "new"

    release_group = session.exec(select(ReleaseGroup)).one()
    tracks = client.get(f"/api/release-groups/{release_group.id}/tracks").json()
    assert [(t["position"], t["recording"]["title"]) for t in tracks] == [
        (1, "Sinnerman"),
        (2, "Feeling Good"),
    ]
    assert all(t["playability"]["state"] == "file" for t in tracks)
    feeling_good = tracks[1]["recording"]["id"]
    ids = client.get(f"/api/recordings/{feeling_good}/external-ids").json()
    assert [(i["scheme"], i["value"]) for i in ids] == [("isrc", "USPR36500001")]
    source = session.exec(select(Source).where(col(Source.uri).endswith("album.flac"))).one()
    assert (source.managed, source.sha256, source.meta) == (
        False,
        "0" * 64,
        {"import_job_id": str(job.id)},
    )


def test_uncertain_match_review_round_trip(
    client: TestClient,
    session: Session,
    job: ImportJob,
    run_fake: Any,
    job_queue: InMemoryConnector,
) -> None:
    make_artist(client, disambiguation="singer")
    other = make_artist(client, disambiguation="someone else")
    assert run_fake() == {job.id: JobState.needs_review}

    read = get_job(client, str(job.id))
    assert (read["state"], read["open_issues"]) == ("needs_review", 1)
    assert read["actions"] == ["review", "retry", "dismiss"]
    [issue] = read["proposal"]["issues"]
    assert issue["id"] == "uncertain_artist:nina"
    assert issue["kind"] == "uncertain_artist"
    assert issue["subject"] == {"type": "artist", "key": "nina", "label": "Nina Simone"}
    assert issue["choices"] == ["pick_candidate", "create_new"]
    assert issue["answer"] is None
    assert {c["subtitle"] for c in issue["candidates"]} == {"singer", "someone else"}
    assert all(c["type"] == "artist" and c["score"] == 100 for c in issue["candidates"])
    assert count(session, ReleaseGroup) == 0  # nothing applied

    answer = {"issue_id": issue["id"], "choice": "pick_candidate", "candidate_id": other["id"]}
    queued = review(client, str(job.id), answer)
    assert queued["state"] == "queued"
    # Shown as answered while it waits to run again.
    [issue] = get_job(client, str(job.id))["proposal"]["issues"]
    assert issue["answer"] == {"choice": "pick_candidate", "candidate_id": other["id"]}
    assert len(job_queue.jobs) == 1
    assert run_fake() == {job.id: JobState.done}

    read = get_job(client, str(job.id))
    [issue] = read["proposal"]["issues"]
    assert issue["answer"] == {"choice": "pick_candidate", "candidate_id": other["id"]}
    assert read["proposal"]["artists"][0]["target"]["id"] == other["id"]
    release_group = session.exec(select(ReleaseGroup)).one()
    assert [n.artist_id for n in release_group.artist_credit.names] == [uuid.UUID(other["id"])]
    assert count(session, Artist) == 2


def test_review_answers_are_validated(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any
) -> None:
    make_artist(client, disambiguation="a")
    make_artist(client, disambiguation="b")
    run_fake()
    path = f"/api/imports/{job.id}/review"
    cases = [
        ({"issue_id": "nope", "choice": "create_new"}, ["body", "answers", 0, "issue_id"]),
        ({"issue_id": "uncertain_artist:nina", "choice": "skip"}, ["body", "answers", 0]),
        (
            {
                "issue_id": "uncertain_artist:nina",
                "choice": "pick_candidate",
                "candidate_id": str(uuid.uuid4()),
            },
            ["body", "answers", 0],
        ),
        ({"issue_id": "uncertain_artist:nina", "choice": "pick_candidate"}, ["body", "answers", 0]),
    ]
    for answer, loc in cases:
        response = client.post(path, json={"answers": [answer]})
        assert response.status_code == 422, answer
        assert response.json()["detail"][0]["loc"] == loc
    assert client.post(path, json={"answers": []}).status_code == 422
    assert (
        client.post(f"/api/imports/{uuid.uuid4()}/review", json={"answers": []}).status_code == 422
    )
    missing = {"answers": [{"issue_id": "x", "choice": "skip"}]}
    assert client.post(f"/api/imports/{uuid.uuid4()}/review", json=missing).status_code == 404

    review(client, str(job.id), {"issue_id": "uncertain_artist:nina", "choice": "create_new"})
    response = client.post(path, json={"answers": [{"issue_id": "x", "choice": "skip"}]})
    assert response.status_code == 409  # queued, not reviewable
    assert response.json() == {"detail": "a queued job cannot be reviewed"}


def test_download_failed_then_retried(
    client: TestClient,
    session: Session,
    job: ImportJob,
    run_fake: Any,
    fake: FakeImporter,
    library_dir: Path,
) -> None:
    fake.pending_download, fake.download_failures = True, 1
    assert run_fake() == {job.id: JobState.needs_review}
    [issue] = get_job(client, str(job.id))["proposal"]["issues"]
    assert issue["kind"] == "download_failed"
    assert issue["subject"]["type"] == "medium"
    assert issue["message"] == "download failed: HTTP 403"
    assert issue["choices"] == ["retry", "skip"]
    work = job_work_dir(library_dir, job.id)
    assert [p.name for p in work.rglob("*") if p.is_file()] == ["song.mp3.part"]

    review(client, str(job.id), {"issue_id": issue["id"], "choice": "retry"})
    assert run_fake() == {job.id: JobState.done}
    assert fake.found_partial  # the second attempt got the first one's directory
    read = get_job(client, str(job.id))
    assert read["proposal"]["issues"] == []
    # Moved to its place in the managed library; the work directory is gone.
    placed = library_dir / "Nina Simone" / "Pastel Blues" / "02 Feeling Good.mp3"
    assert placed.is_file()
    assert not work.exists()
    [medium] = [m for m in read["proposal"]["media"] if m["key"] == "two"]
    placed_uri = "ep://library/Nina%20Simone/Pastel%20Blues/02%20Feeling%20Good.mp3"
    assert (medium["path"], medium["download"], medium["managed"]) == (placed_uri, False, True)
    file = session.exec(select(Source).where(Source.uri == placed_uri)).one()
    assert (file.managed, file.codec, file.size) == (True, "mp3", placed.stat().st_size)
    assert file.sha256 is not None and len(file.sha256) == 64
    assert file.parent is not None
    assert (file.parent.kind, file.parent.uri) == ("youtube", "https://youtu.be/feeling-good")


def test_download_is_reused_after_a_failed_apply(
    client: TestClient,
    session: Session,
    job: ImportJob,
    run_fake: Any,
    fake: FakeImporter,
    library_dir: Path,
) -> None:
    fake.pending_download, fake.fail_apply = True, True
    assert run_fake() == {job.id: JobState.failed}
    assert get_job(client, str(job.id))["error"] == "RuntimeError: radio tables are full"
    work = job_work_dir(library_dir, job.id)
    assert [p.name for p in work.rglob("*") if p.is_file()] == ["song.mp3"]
    # The file placed in the library while applying was removed again, and so was the cover.
    assert [p for p in library_dir.rglob("*") if p.is_file() and ".downloads" not in p.parts] == []
    assert count(session, Source) == 0

    fake.fail_apply = False
    client.post(f"/api/imports/{job.id}/retry")
    assert run_fake() == {job.id: JobState.done}
    assert fake.downloads == 1
    assert (library_dir / "Nina Simone" / "Pastel Blues" / "02 Feeling Good.mp3").is_file()
    assert not work.exists()
    applied = fake.applied
    assert applied is not None
    assert (set(applied.sources), set(applied.files)) == ({"t1", "t2"}, {"one", "two"})
    assert applied.sources["t2"] is applied.files["two"]

    # Run again: the origin is a source already, so nothing is downloaded or created.
    sources = count(session, Source)
    client.post(f"/api/imports/{job.id}/retry")
    assert run_fake() == {job.id: JobState.done}
    assert (fake.downloads, count(session, Source)) == (1, sources)
    assert session.exec(select(ReleaseGroup)).one().cover_uri is not None


def test_dismiss_deletes_downloads(
    client: TestClient, job: ImportJob, run_fake: Any, fake: FakeImporter, library_dir: Path
) -> None:
    fake.pending_download, fake.download_failures = True, 1
    assert run_fake() == {job.id: JobState.needs_review}
    work = job_work_dir(library_dir, job.id)
    assert work.exists()
    assert client.post(f"/api/imports/{job.id}/dismiss").status_code == 200
    assert not work.exists()


def test_failed_job_stays_in_inbox_until_dismissed(
    client: TestClient, job: ImportJob, run_fake: Any, fake: FakeImporter
) -> None:
    fake.fail = ImportFailed("the page is gone")
    assert run_fake() == {job.id: JobState.failed}
    read = get_job(client, str(job.id))
    assert (read["error"], read["actions"]) == ("the page is gone", ["retry", "dismiss"])
    assert read["log"][-1]["level"] == "error"
    inbox = client.get("/api/imports", params={"state": ["needs_review", "failed"]}).json()
    assert [j["id"] for j in inbox] == [str(job.id)]
    assert [j["id"] for j in client.get("/api/imports", params={"attention": True}).json()] == [
        str(job.id)
    ]
    assert client.get("/api/imports", params={"attention": False}).json() == []

    fake.fail = None
    assert client.post(f"/api/imports/{job.id}/retry").json()["state"] == "queued"
    assert run_fake() == {job.id: JobState.done}
    assert get_job(client, str(job.id))["error"] is None

    other = client.post("/api/imports", json={"kind": "folder", "input": "/nope"})
    assert other.status_code == 422
    fake.fail = ImportFailed("again")
    client.post(f"/api/imports/{job.id}/retry")
    run_fake()
    assert client.post(f"/api/imports/{job.id}/dismiss").json()["state"] == "dismissed"
    assert client.post(f"/api/imports/{job.id}/dismiss").status_code == 409
    assert client.post(f"/api/imports/{job.id}/retry").status_code == 409
    assert client.get("/api/imports", params={"state": "failed"}).json() == []


def test_error_while_applying_rolls_back(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any, fake: FakeImporter
) -> None:
    # A recording that does not exist: applying fails after creating the artist.
    fake.recording_target = ExistingTarget(id=uuid.uuid4(), label="gone")
    assert run_fake() == {job.id: JobState.failed}
    read = get_job(client, str(job.id))
    assert read["error"].startswith("NoResultFound")
    assert any("Traceback" in entry["message"] for entry in read["log"])
    assert read["proposal"] is not None  # what it tried to apply
    assert count(session, Artist) == count(session, ReleaseGroup) == count(session, Source) == 0


def test_retrying_a_done_job_creates_nothing_new(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any
) -> None:
    run_fake()
    counts = [count(session, m) for m in (Artist, ReleaseGroup, Recording, Source)]
    client.post(f"/api/imports/{job.id}/retry")
    assert run_fake() == {job.id: JobState.done}
    assert [count(session, m) for m in (Artist, ReleaseGroup, Recording, Source)] == counts
    # The second run matched everything it had created the first time.
    proposal = get_job(client, str(job.id))["proposal"]
    assert proposal["releases"][0]["target"]["kind"] == "existing"


def test_only_queued_jobs_run(
    client: TestClient, job: ImportJob, run_fake: Any, fake: FakeImporter
) -> None:
    assert client.post(f"/api/imports/{job.id}/dismiss").status_code == 409  # cancel it instead
    assert client.post(f"/api/imports/{job.id}/cancel").json()["state"] == "dismissed"
    assert run_fake() == {job.id: None}
    assert fake.builds == 0


def test_list_import_jobs(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any
) -> None:
    second = create_import(session, ImportKind.youtube, "https://example.com/second")
    session.commit()
    listed = client.get("/api/imports").json()
    assert [j["id"] for j in listed] == [str(second.id), str(job.id)]
    assert listed[0]["progress"] == {
        "stage": None,
        "step": None,
        "done": 0,
        "total": None,
        "fraction": None,
    }
    # Waiting behind the first one; actions: cancel.
    assert (listed[0]["waiting_for"], listed[1]["waiting_for"]) == (str(job.id), None)
    assert listed[0]["actions"] == ["cancel"]
    assert client.get("/api/imports", params={"kind": "folder"}).json() == []
    assert client.get("/api/imports", params={"state": "done"}).json() == []
    run_fake()
    assert len(client.get("/api/imports", params={"state": "done"}).json()) == 2


def test_list_import_jobs_by_attention(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any, fake: FakeImporter
) -> None:
    """``attention=true`` lists the inbox (``needs_review``, ``failed``),
    ``attention=false`` the others: the two never overlap and together are the list."""
    fake.fail = ImportFailed("the page is gone")
    assert run_fake() == {job.id: JobState.failed}
    jobs = {}
    for name, state in [
        ("done", JobState.done),
        ("review", JobState.needs_review),
        ("queued", JobState.queued),
    ]:
        jobs[name] = create_import(session, ImportKind.youtube, f"https://example.com/{name}")
        jobs[name].state = state
        session.commit()  # one transaction each: distinct created_at
    review, done, queued = jobs["review"], jobs["done"], jobs["queued"]

    def ids(**params: Any) -> list[str]:
        response = client.get("/api/imports", params=params)
        assert response.status_code == 200
        return [j["id"] for j in response.json()]

    assert ids(attention=True) == [str(review.id), str(job.id)]
    assert ids(attention=False) == [str(queued.id), str(done.id)]
    assert ids(attention=True, state="failed") == [str(job.id)]
    assert ids(attention=False, state=["failed", "done"]) == [str(done.id)]
    paged = client.get("/api/imports", params={"attention": True, "limit": 1, "offset": 1})
    assert ([j["id"] for j in paged.json()], paged.headers["x-total-count"]) == ([str(job.id)], "2")
    assert sorted(ids()) == sorted(ids(attention=True) + ids(attention=False))


def test_stale_answer_is_ignored_and_asked_again(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any
) -> None:
    """An answer picking a candidate that a later run no longer offers (the library or
    MusicBrainz changed) does not apply: the issue is open again."""
    make_artist(client, disambiguation="a")
    gone = make_artist(client, disambiguation="b")
    run_fake()
    answer = {"issue_id": "uncertain_artist:nina", "choice": "pick_candidate"}
    review(client, str(job.id), {**answer, "candidate_id": gone["id"]})
    assert client.delete(f"/api/artists/{gone['id']}").status_code == 204
    make_artist(client, disambiguation="c")
    assert run_fake() == {job.id: JobState.needs_review}
    read = get_job(client, str(job.id))
    [issue] = read["proposal"]["issues"]
    assert issue["answer"] is None
    assert gone["id"] not in {c["id"] for c in issue["candidates"]}
    assert any("no longer fits" in entry["message"] for entry in read["log"])
    assert count(session, ReleaseGroup) == 0


def test_worker_start_requeues_interrupted_and_lost_jobs(
    session: Session, job: ImportJob, job_queue: InMemoryConnector
) -> None:
    lost = create_import(session, ImportKind.youtube, "https://example.com/lost")
    job.state = JobState.applying
    session.commit()
    job_queue.jobs.clear()  # both queue entries are gone (a crash, a failed task)
    assert set(recover_interrupted_jobs(session)) == {job.id, lost.id}
    assert job.state is JobState.queued
    assert sorted(j["args"]["job_id"] for j in job_queue.jobs.values()) == sorted(
        [str(job.id), str(lost.id)]
    )
    assert recover_interrupted_jobs(session) == []  # queued once only


def test_worker_start_removes_work_dirs_of_finished_jobs(
    session: Session, job: ImportJob, library_dir: Path
) -> None:
    """A worker that stopped before removing a done or dismissed job's work directory
    (or one of a deleted job): the next one removes it, and keeps those of jobs that may
    still use theirs (partial downloads for a retry)."""
    failed = create_import(session, ImportKind.youtube, "https://example.com/failed")
    failed.state = JobState.failed
    job.state = JobState.dismissed
    session.commit()
    gone = uuid.uuid4()
    for job_id in job.id, failed.id, gone:
        (job_work_dir(library_dir, job_id) / "medium").mkdir(parents=True)
    assert set(discard_stale_work(session, library_dir)) == {job.id, gone}
    assert not job_work_dir(library_dir, job.id).exists()
    assert (job_work_dir(library_dir, failed.id) / "medium").is_dir()


def test_worker_start_with_queued_jobs_on_postgres(session: Session) -> None:
    """On the real queue (not ``InMemoryConnector``): a job that has its queue entry
    already is skipped in a savepoint, and the jobs after it are still checked (a
    duplicate once aborted the transaction, and the worker never started)."""
    with defer_app.replace_connector(SyncPsycopgConnector()):
        jobs = [
            create_import(session, ImportKind.youtube, f"https://example.com/{i}") for i in range(3)
        ]
        session.commit()
        assert recover_interrupted_jobs(session) == []
        lost = jobs[1]
        session.connection().execute(
            text("DELETE FROM procrastinate_jobs WHERE queueing_lock = :lock"),
            {"lock": str(lost.id)},
        )
        assert recover_interrupted_jobs(session) == [lost.id]


def test_job_held_up_by_musicbrainz_is_retried_later(
    session: Session,
    job: ImportJob,
    fake: FakeImporter,
    settings: Settings,
    job_queue: InMemoryConnector,
) -> None:
    """A run that failed because MusicBrainz could not be asked is retried by the worker
    by itself after ``AUTO_RETRY_DELAYS``, until it gets through or the delays run out;
    one scheduled before the job changed does nothing."""
    unavailable = ImportFailed("MusicBrainz search failed: busy")
    unavailable.__cause__ = MusicBrainzUnavailable("MusicBrainz returned 503")
    fake.fail = unavailable
    importers: dict[ImportKind, Importer] = {ImportKind.youtube: fake}

    def run(**retry: Any) -> JobState | None:
        job_queue.jobs.clear()
        return run_import_job(session, job.id, importers, MockMusicBrainz(), settings, **retry)

    def scheduled() -> dict[str, Any]:
        [entry] = job_queue.jobs.values()
        delay = entry["scheduled_at"] - utcnow()
        assert entry["queueing_lock"] is None
        args = dict(entry["args"])
        assert args.pop("job_id") == str(job.id)
        return {"delay": round(delay.total_seconds() / 60), **args}

    assert run() is JobState.failed
    retry = scheduled()
    assert (retry.pop("delay"), retry["auto_retry"]) == (15, 1)
    assert "retrying automatically in 15 minutes" in job.log[-1]["message"]
    assert run(**retry) is JobState.failed
    assert any("retrying automatically (1 of 3)" in entry["message"] for entry in job.log)
    retry = scheduled()
    assert (retry.pop("delay"), retry["auto_retry"]) == (60, 2)

    # The user changed the job meanwhile: the retry scheduled before does nothing.
    stale = dict(retry)
    job.error = "looked at"
    session.commit()
    assert run(**stale) is None
    assert job.state is JobState.failed and fake.builds == 2

    job.state = JobState.queued  # the user's retry: the delays start again
    session.commit()
    assert run() is JobState.failed
    retry = scheduled()
    del retry["delay"]
    fake.fail = None
    assert run(**retry) is JobState.done
    assert job_queue.jobs == {}  # nothing held it up

    fake.fail = ImportFailed("not a YouTube URL")  # not worth an automatic retry
    job.state = JobState.queued
    session.commit()
    assert run() is JobState.failed
    assert job_queue.jobs == {}
    fake.fail = unavailable
    job.state = JobState.queued
    session.commit()
    assert run(auto_retry=3, stamp=None) is JobState.failed  # the last one
    assert job_queue.jobs == {}
    assert "not retried automatically any more" in job.log[-1]["message"]


# Incoming artists without MBID: MusicBrainz first, then strict names


class ArtistSearchMusicBrainz(MockMusicBrainz):
    """Finds Nina Simone (``NINA``) on a "Pastel Blues" release; or fails."""

    def __init__(self, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail
        self.searches = 0

    def search_releases(self, query: str, limit: int = 25) -> list[MBRelease]:
        self.searches += 1
        if self.fail:
            raise MusicBrainzUnavailable("MusicBrainz request failed: timed out")
        nina = {"id": str(NINA), "name": "Nina Simone", "sort-name": "Simone, Nina"}
        hit = {
            "id": str(uuid.uuid4()),
            "title": "Pastel Blues",
            "score": 100,
            "artist-credit": [{"name": "Nina Simone", "artist": nina}],
        }
        return [MBRelease.model_validate(hit)]


NINA = uuid.UUID("af8e4cc5-ef54-458d-a194-7b210acf638f")


def test_musicbrainz_tells_homonyms_apart(
    client: TestClient,
    session: Session,
    job: ImportJob,
    fake: FakeImporter,
    settings: Settings,
    job_queue: InMemoryConnector,
) -> None:
    """The artist is MusicBrainz's Nina Simone: the homonym with another MBID is not a
    candidate, the one without MBID matches by name and gains the MBID."""
    make_artist(client, disambiguation="someone else", mbid=str(uuid.uuid4()))
    plain = make_artist(client)
    mb = ArtistSearchMusicBrainz()
    states = run_queued(session, job_queue, settings, mb, importers={ImportKind.youtube: fake})
    assert states == {job.id: JobState.done}
    read = get_job(client, str(job.id))
    assert read["proposal"]["issues"] == []
    assert read["proposal"]["artists"][0]["target"]["id"] == plain["id"]
    assert session.get_one(Artist, uuid.UUID(plain["id"])).mbid == NINA
    assert mb.searches == 1


def test_musicbrainz_errors_fall_back_to_names(
    client: TestClient,
    session: Session,
    job: ImportJob,
    fake: FakeImporter,
    settings: Settings,
    job_queue: InMemoryConnector,
) -> None:
    make_artist(client, disambiguation="a")
    make_artist(client, disambiguation="b")
    mb = ArtistSearchMusicBrainz(fail=True)
    states = run_queued(session, job_queue, settings, mb, importers={ImportKind.youtube: fake})
    assert states == {job.id: JobState.needs_review}
    read = get_job(client, str(job.id))
    [issue] = read["proposal"]["issues"]
    assert issue["kind"] == "uncertain_artist"
    assert any("artist lookup failed" in entry["message"] for entry in read["log"])


def test_lookups_left_out_are_retried_later(
    client: TestClient,
    session: Session,
    job: ImportJob,
    fake: FakeImporter,
    settings: Settings,
    job_queue: InMemoryConnector,
) -> None:
    """A run that went through without some MusicBrainz lookups (here the artist's) is
    retried later as well, to do them."""
    job_queue.jobs.clear()
    mb = ArtistSearchMusicBrainz(fail=True)
    importers: dict[ImportKind, Importer] = {ImportKind.youtube: fake}
    assert run_import_job(session, job.id, importers, mb, settings) is JobState.done
    [entry] = job_queue.jobs.values()
    assert entry["args"]["auto_retry"] == 1
    messages = [entry["message"] for entry in get_job(client, str(job.id))["log"]]
    assert "artist lookup failed for 1 artist(s), matched by name: 'Nina Simone'" in messages[-3]
    assert messages[-1].startswith("1 MusicBrainz lookup(s) left out")


def test_close_name_offers_new_first(
    client: TestClient, session: Session, job: ImportJob, run_fake: Any
) -> None:
    """A name within the edit budget is asked, but "new" is the likelier answer: first."""
    make_artist(client, "Nina Simon")
    assert run_fake() == {job.id: JobState.needs_review}
    [issue] = get_job(client, str(job.id))["proposal"]["issues"]
    assert issue["kind"] == "uncertain_artist"
    assert issue["choices"] == ["create_new", "pick_candidate"]
    assert issue["candidates"][0]["score"] < 85


def test_running_job_notices_cancel(session: Session, settings: Settings) -> None:
    job = create_import(session, ImportKind.youtube, "https://youtu.be/x")
    job.state = JobState.running
    session.commit()
    with MusicBrainz() as musicbrainz:
        ctx = JobContext(session, job, musicbrainz, settings)
        ctx.log("working")
        session.get_one(ImportJob, job.id).state = JobState.dismissed  # the API's cancel
        session.commit()
        with pytest.raises(JobCancelled):
            ctx.advance()
        # The worker's own state change (here: stopping for review) does not win.
        with pytest.raises(JobCancelled):
            ctx.set_state(JobState.needs_review)
        assert session.get_one(ImportJob, job.id).state is JobState.dismissed
