"""What the app shows that the server knows: play states, counts, details, search
groups, import progress and cancelling, host paths, server info."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.importers.framework import JobCancelled, JobContext
from ep.importers.proposal import (
    CandidateType,
    Choice,
    IncomingArtist,
    IncomingCreditPart,
    IncomingMedium,
    IncomingRelease,
    IncomingTrack,
    Issue,
    IssueCandidate,
    IssueKind,
    Proposal,
    Subject,
    SubjectType,
)
from ep.jobs.queue import create_import
from ep.metadata.musicbrainz import MusicBrainz
from ep.models import (
    ImportJob,
    ImportKind,
    JobStage,
    JobState,
)
from ep.settings import Settings
from tests.helpers import (
    TIMESTAMP,
    make_artist,
    make_recording,
)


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


def proposal_with_issue(audio_dir: Path) -> Proposal:
    credit_ = [IncomingCreditPart(artist_key="nina", credited_name="Nina Simone")]
    return Proposal(
        media=[IncomingMedium(key="m", path=str(audio_dir / "song.mp3"))],
        artists=[IncomingArtist(key="nina", name="Nina Simone")],
        releases=[
            IncomingRelease(
                key="rg",
                title="Pastel Blues",
                credit=credit_,
                tracks=[
                    IncomingTrack(
                        key="t", medium_key="m", position=1, title="Sinnerman", credit=credit_
                    )
                ],
            )
        ],
        issues=[
            Issue(
                id="uncertain_recording:t",
                kind=IssueKind.uncertain_recording,
                message="Is 'Sinnerman' one of these?",
                subject=Subject(type=SubjectType.track, key="t", label="Sinnerman"),
                candidates=[
                    IssueCandidate(
                        type=CandidateType.recording, id=uuid.uuid4(), title="S", score=80
                    )
                ],
                choices=[Choice.pick_candidate, Choice.create_new],
            )
        ],
    )


def test_import_summary_preview_and_queue(
    client: TestClient, session: Session, audio_dir: Path, settings: Settings
) -> None:
    other = make_recording(client, make_artist(client), "Another")
    review = create_import(
        session, ImportKind.youtube, "https://www.youtube.com/watch?v=GSWtPDAN3PE"
    )
    review.state = JobState.needs_review
    review.proposal = proposal_with_issue(audio_dir).model_dump(mode="json")
    running = create_import(session, ImportKind.bandcamp, "https://a.bandcamp.com/album/b")
    running.state, running.stage = JobState.running, JobStage.download
    running.progress_done, running.progress_total, running.progress_item = 1, 4, 0.5
    session.commit()
    waiting = create_import(session, ImportKind.folder, str(audio_dir))
    session.commit()

    summary = client.get("/imports/summary").json()
    assert {k: summary[k] for k in ("queued", "running", "needs_review", "failed")} == {
        "queued": 1,
        "running": 1,
        "needs_review": 1,
        "failed": 0,
    }
    assert summary["running_fraction"] == pytest.approx(1.5 / 4)
    assert TIMESTAMP.match(summary["changed_at"])

    jobs = {j["id"]: j for j in client.get("/imports").json()}
    job = jobs[str(review.id)]
    assert (job["title"], job["subtitle"], job["link_kind"]) == (
        "Pastel Blues",
        "Nina Simone",
        "youtube_video",
    )
    assert job["first_issue"] == {
        "id": "uncertain_recording:t",
        "kind": "uncertain_recording",
        "message": "Is 'Sinnerman' one of these?",
    }
    assert job["counts"] == {"tracks": 1, "failed": 0}
    assert jobs[str(running.id)]["progress"]["step"] == "downloading"
    assert jobs[str(waiting.id)]["waiting_for"] == str(running.id)
    assert TIMESTAMP.match(job["created_at"])

    # Preview the incoming track's audio.
    stream_url = client.get(f"/imports/{review.id}").json()["stream_urls"]["t"]
    assert stream_url == f"/imports/{review.id}/stream?track_key=t"
    stream = client.get(stream_url)
    assert stream.status_code == 200
    assert stream.content == (audio_dir / "song.mp3").read_bytes()
    assert client.get(f"/imports/{review.id}/stream", params={"track_key": "x"}).status_code == 404

    # "Search the library for another": any recording is a valid pick.
    answer = {"issue_id": "uncertain_recording:t", "choice": "pick_candidate"}
    ok = client.post(
        f"/imports/{review.id}/review", json={"answers": [{**answer, "candidate_id": other["id"]}]}
    )
    assert ok.status_code == 200, ok.text
    bad = {**answer, "candidate_id": str(uuid.uuid4())}
    session.get_one(ImportJob, review.id).state = JobState.needs_review
    session.commit()
    assert client.post(f"/imports/{review.id}/review", json={"answers": [bad]}).status_code == 422

    # Cancelling: a queued job at once, a running one at its next step.
    assert client.post(f"/imports/{waiting.id}/cancel").json()["state"] == "dismissed"
    assert client.post(f"/imports/{running.id}/cancel").json()["state"] == "dismissed"
    assert client.post(f"/imports/{running.id}/cancel").status_code == 409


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
