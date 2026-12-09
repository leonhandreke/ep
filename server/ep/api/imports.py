"""Import jobs: the user's decision inbox.

``POST /imports`` queues a job; the worker builds its proposal and either applies it or
stops at ``needs_review`` with typed issues. The client answers them by issue id
(``POST /imports/{id}/review``), which queues the job again; ``retry`` runs it again
from the start (keeping the answers), ``dismiss`` takes it out of the inbox.

Job summaries carry ``title`` and ``subtitle`` (what is imported and its credit or show),
``cover_url``, ``link_kind``, ``repository``, ``first_issue`` (id,
kind, message; a blocking one first), ``counts`` (tracks; failures a retry tries again),
``created`` (rows the last apply created; ``loose_recordings``: recordings on no
track), ``created_entities`` (the release groups, loose recordings and artists it
created, to go to), ``existing`` (a release conflict's release
group), ``waiting_for`` (the job ahead in the queue) and ``progress`` with the
user-facing ``step`` (metadata, matching, downloading, applying) and ``fraction`` (a
running download counted partly: ``import_job.progress_item``).

``GET /imports?attention=true`` lists the jobs that wait for the user (``needs_review``,
``failed``: ``ep.models.operations.ATTENTION``), ``attention=false`` the others.
``GET /imports/summary`` is the cheap poll (counts per state, running fraction, watched
repositories, radio entries with MusicBrainz candidates to review, ``changed_at``).
``POST /imports/{id}/cancel`` stops a queued, running or waiting-for-proxy job (the
worker checks on every commit of the job's progress, killing a running download; an
``applying`` job finishes): it becomes ``dismissed``. ``GET /imports/{id}/stream?
track_key=`` serves an incoming track's file, to preview it in review (once the file is
there). An uncertain artist, release group or recording may be answered with any library
row of that type (``pick_candidate``), not only a candidate.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, func, select

from ep.api.deps import PAGED, PageDep, SessionDep, SettingsDep, get_or_404
from ep.api.errors import CONFLICT, NOT_FOUND, ErrorRead, not_found, unprocessable
from ep.api.inputs import check_folder_input
from ep.api.reads.imports import job_proposal, job_read, job_summaries, progress_read
from ep.api.schemas import (
    ImportCreate,
    ImportJobRead,
    ImportJobSummary,
    ImportsSummaryRead,
    ReviewRequest,
)
from ep.importers.framework import (
    ATTENTION,
    CANCELLABLE,
    DISMISSABLE,
    PICK_ANY,
    RETRYABLE,
    REVIEWABLE,
    answer_fits,
    discard_work,
    record_answers,
    requeue,
)
from ep.importers.proposal import (
    Answer,
    Choice,
    Proposal,
)
from ep.jobs.queue import create_import, enqueue_import
from ep.metadata import bandcamp, mixcloud, nts
from ep.metadata.ytdlp import youtube_url
from ep.models import ImportJob, ImportKind, JobState
from ep.probe import media_type_of_path
from ep.repositories import InvalidUri, NotInRepository, confined_path
from ep.review_queue import review_count

router = APIRouter(prefix="/imports", tags=["imports"])


def check_url_input(kind: ImportKind, url: str, loc: tuple[str, ...]) -> str:
    """The canonical URL for a Bandcamp, YouTube, NTS or Mixcloud import (the job's input)."""
    match kind:
        case ImportKind.bandcamp:
            canonical = bandcamp.canonical_url(url)
            expected = "a Bandcamp album or track page URL (https://<name>.bandcamp.com/album/...)"
        case ImportKind.youtube:
            parsed = youtube_url(url)
            canonical = parsed.url if parsed else None
            expected = "a YouTube video or playlist URL"
        case ImportKind.nts:
            ref = nts.episode_ref(url)
            canonical = ref.url if ref else None
            expected = "an NTS episode URL (https://www.nts.live/shows/<show>/episodes/<episode>)"
        case ImportKind.mixcloud:
            cloudcast = mixcloud.cloudcast_ref(url)
            canonical = cloudcast.url if cloudcast else None
            expected = "a Mixcloud show or mix URL (https://www.mixcloud.com/<user>/<show>/)"
        case _:
            message = f"{kind} imports are not available yet"
            raise unprocessable(("kind",), message, kind, "value_error")
    if canonical is None:
        raise unprocessable(loc, f"must be {expected}", url, "value_error")
    return canonical


@router.post("", status_code=status.HTTP_201_CREATED)
def create_import_job(
    body: ImportCreate, session: SessionDep, settings: SettingsDep
) -> ImportJobRead:
    """Queue an import. ``folder``: a directory in a repository (its ``ep://`` URI),
    imported in place.
    ``bandcamp``: an album or track page; ``youtube``: a video (with chapters: a
    single-file album) or a playlist (one release group); ``nts``: an NTS episode page
    (the episode with its tracklist matched against the library); ``mixcloud``: a
    Mixcloud show or mix (a radio episode of its uploader's, with its tracklist if it
    has one); downloaded into the
    managed repository. URLs are stored canonical (tracking parameters dropped)."""
    if body.kind is ImportKind.folder:
        check_folder_input(body.input, settings, ("input",))
        job_input = body.input
    else:
        job_input = check_url_input(body.kind, body.input, ("input",))
    job = create_import(session, body.kind, job_input)
    session.commit()
    return job_read(session, settings, job)


@router.get("/summary")
def get_imports_summary(session: SessionDep, settings: SettingsDep) -> ImportsSummaryRead:
    """How many jobs are in each active state, how far the running one is, how many
    repositories are watched, and when any job last changed: cheap to poll (an aggregate);
    reload ``GET /imports`` when ``changed_at`` moves. Also how many radio entries have
    MusicBrainz candidates to review (``GET /match-review``)."""
    counts = {
        state: func.count(col(ImportJob.id)).filter(col(ImportJob.state) == state)
        for state in (
            JobState.queued,
            JobState.waiting_for_proxy,
            JobState.needs_review,
            JobState.failed,
        )
    }
    running = func.count(col(ImportJob.id)).filter(
        col(ImportJob.state).in_((JobState.running, JobState.applying))
    )
    row = (
        session.connection()
        .execute(
            sa_select(
                counts[JobState.queued],
                counts[JobState.waiting_for_proxy],
                running,
                counts[JobState.needs_review],
                counts[JobState.failed],
                func.max(ImportJob.updated_at),
            )
        )
        .one()
    )
    queued, waiting_for_proxy, n_running, needs_review, failed, changed_at = row
    fraction = None
    if n_running:
        job = session.exec(
            select(ImportJob)
            .where(col(ImportJob.state).in_((JobState.running, JobState.applying)))
            .order_by(col(ImportJob.updated_at))
            .limit(1)
        ).first()
        fraction = progress_read(job).fraction if job else None
    return ImportsSummaryRead(
        queued=queued,
        waiting_for_proxy=waiting_for_proxy,
        running=n_running,
        needs_review=needs_review,
        failed=failed,
        running_fraction=fraction,
        watching=sum(repository.watched for repository in settings.repositories.values()),
        match_review=review_count(session),
        changed_at=changed_at,
    )


@router.get("", responses=PAGED)
def list_import_jobs(
    session: SessionDep,
    settings: SettingsDep,
    page: PageDep,
    state: Annotated[list[JobState] | None, Query()] = None,
    kind: ImportKind | None = None,
    attention: Annotated[
        bool | None,
        Query(
            description="true: only jobs that need attention (``needs_review``, ``failed``: "
            "the inbox); false: only the others. Combines with ``state``."
        ),
    ] = None,
) -> list[ImportJobSummary]:
    """Jobs, newest first. The inbox: ``attention=true`` (``needs_review`` and
    ``failed`` jobs, waiting for an answer, a retry or a dismiss); the rest of the queue
    without them: ``attention=false``. Each with what it imports (title, cover, counts),
    its progress, what it is stuck on and the job a queued one waits for."""
    statement = select(ImportJob)
    if state:
        statement = statement.where(col(ImportJob.state).in_(state))
    if attention is not None:
        in_inbox = col(ImportJob.state).in_(ATTENTION)
        statement = statement.where(in_inbox if attention else ~in_inbox)
    if kind:
        statement = statement.where(ImportJob.kind == kind)
    jobs = session.exec(
        page.apply(session, statement).order_by(col(ImportJob.created_at).desc(), col(ImportJob.id))
    ).all()
    return job_summaries(session, settings, jobs)


@router.get("/{id}", responses=NOT_FOUND)
def get_import_job(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ImportJobRead:
    """State, progress, log and proposal (with its issues) of a job."""
    return job_read(session, settings, get_or_404(session, ImportJob, id))


def _job_in(session: Session, id: uuid.UUID, states: frozenset[JobState], action: str) -> ImportJob:
    """The job, locked for this transaction (the worker claims a queued job with a
    conditional update, which waits for the lock and then sees the new state)."""
    job = get_or_404(session, ImportJob, id, lock=True)
    if job.state not in states:
        raise HTTPException(status.HTTP_409_CONFLICT, f"a {job.state} job cannot be {action}")
    return job


@router.post("/{id}/review", responses=NOT_FOUND | CONFLICT)
def review_import_job(
    id: uuid.UUID, body: ReviewRequest, session: SessionDep, settings: SettingsDep
) -> ImportJobRead:
    """Answer issues by id, then run the job again with the answers.

    Each answer must be one of its issue's ``choices`` (and, for ``pick_candidate``, name
    one of its candidates); answered issues can be answered again. ``retry`` clears a
    stored answer and simply runs again. 422 for an unknown issue or a choice that does
    not fit; 409 unless the job is ``needs_review`` or ``failed``.
    """
    job = _job_in(session, id, REVIEWABLE, "reviewed")
    issues = {issue.id: issue for issue in (job_proposal(job) or Proposal()).issues}
    answers: dict[str, Answer] = {}
    for index, given in enumerate(body.answers):
        issue = issues.get(given.issue_id)
        if issue is None:
            raise unprocessable(("answers", index, "issue_id"), "no such issue", given.issue_id)
        answer = Answer(choice=given.choice, candidate_id=given.candidate_id)
        fits = (
            Choice.retry in issue.choices
            if answer.choice is Choice.retry
            else answer_fits(issue, answer, session)
        )
        if not fits:
            message = f"not one of the issue's choices ({', '.join(issue.choices)})"
            if answer.choice is Choice.pick_candidate:
                message = "candidate_id must be the id of one of the issue's candidates"
                if issue.kind in PICK_ANY:
                    message += " or of a library row of their type"
            raise unprocessable(
                ("answers", index), message, given.model_dump(mode="json"), "value_error"
            )
        answers[issue.id] = answer
    record_answers(job, answers)
    enqueue_import(session, job.id)
    session.commit()
    return job_read(session, settings, job)


@router.post("/{id}/retry", responses=NOT_FOUND | CONFLICT)
def retry_import_job(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ImportJobRead:
    """Run a ``needs_review``, ``failed`` or ``done`` job again from the start, with its
    answers: failed downloads and reads are tried again (``ImportCountsRead.failed``).
    A done job creates nothing new: files already imported are left out."""
    job = _job_in(session, id, RETRYABLE, "retried")
    requeue(job)
    enqueue_import(session, job.id)
    session.commit()
    return job_read(session, settings, job)


@router.post("/{id}/dismiss", responses=NOT_FOUND | CONFLICT)
def dismiss_import_job(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ImportJobRead:
    """Take a ``needs_review`` or ``failed`` job out of the inbox. Nothing more is
    imported, and its downloads are deleted; the watcher does not queue the folder again
    until it changes."""
    job = _job_in(session, id, DISMISSABLE, "dismissed")
    job.state = JobState.dismissed
    session.commit()
    discard_work(settings.library_dir, job.id)
    return job_read(session, settings, job)


@router.post("/{id}/cancel", responses=NOT_FOUND | CONFLICT)
def cancel_import_job(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ImportJobRead:
    """Stop a ``queued`` or ``running`` job and take it out of the queue (it becomes
    ``dismissed``). A running job stops at its next step (a running download is
    killed); what it fetched is deleted and nothing is imported. A job already writing
    to the library (``applying``) finishes: 409."""
    job = _job_in(session, id, CANCELLABLE, "cancelled")
    running = job.state is JobState.running
    job.state = JobState.dismissed
    session.commit()
    if not running:  # a running job's worker deletes them once it stops
        discard_work(settings.library_dir, job.id)
    return job_read(session, settings, job)


@router.get(
    "/{id}/stream",
    response_class=FileResponse,
    responses=NOT_FOUND
    | {
        status.HTTP_409_CONFLICT: {
            "model": ErrorRead,
            "description": "The track's audio is not available (not downloaded yet)",
        },
        status.HTTP_200_OK: {"content": {"audio/*": {}}, "description": "The whole audio file"},
        status.HTTP_206_PARTIAL_CONTENT: {
            "content": {"audio/*": {}},
            "description": "The requested byte range (Range header)",
        },
    },
)
def stream_import_track(
    id: uuid.UUID,
    track_key: Annotated[str, Query(min_length=1)],
    session: SessionDep,
    settings: SettingsDep,
) -> FileResponse:
    """The audio file of an incoming track (``IncomingTrack.key``), to preview it in
    review: the whole file of its medium, with HTTP Range; play the track's
    ``start_ms``..``end_ms``. 409 while the medium is not downloaded (or has no audio)."""
    job = get_or_404(session, ImportJob, id)
    proposal = job_proposal(job) or Proposal()
    track = next((t for t in proposal.all_tracks() if t.key == track_key), None)
    if track is None:
        raise not_found(f"import_job {id} has no track {track_key!r}")
    medium = next((m for m in proposal.media if m.key == track.medium_key), None)
    if medium is None or medium.path is None or medium.download:
        raise HTTPException(status.HTTP_409_CONFLICT, "the track's audio is not available")
    try:
        path = confined_path(medium.path, settings)
    except InvalidUri, NotInRepository:
        path = None
    if path is None or not path.is_file():
        raise HTTPException(status.HTTP_409_CONFLICT, "the track's audio is not available")
    return FileResponse(path, media_type=medium.media_type or media_type_of_path(path))
