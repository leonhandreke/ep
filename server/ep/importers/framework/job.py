"""Running a job: claiming a queued job and taking it through build, match, review,
download and apply to its final state.
"""

import traceback
import uuid
from collections.abc import Callable

from sqlalchemy import update
from sqlmodel import Session, col

from ep.importers.framework.apply import apply_proposal
from ep.importers.framework.context import (
    Importer,
    ImportFailed,
    JobCancelled,
    JobContext,
    WaitingForProxy,
)
from ep.importers.framework.downloads import _download
from ep.importers.framework.match import match_proposal
from ep.importers.framework.paths import discard_work
from ep.importers.proposal import IssueKind, LogEntry, LogLevel, Proposal
from ep.metadata.musicbrainz import MusicBrainz, MusicBrainzUnavailable
from ep.metadata.popularity import NO_POPULARITY, Popularity
from ep.models import ImportJob, ImportKind, JobStage, JobState
from ep.models.base import utcnow
from ep.settings import Settings


def claim(session: Session, job_id: uuid.UUID) -> ImportJob | None:
    """Move a queued job to running; None if it is not queued (taken, or dismissed)."""
    result = session.exec(
        update(ImportJob)
        .where(col(ImportJob.id) == job_id, col(ImportJob.state) == JobState.queued)
        .values(
            state=JobState.running,
            stage=None,
            progress_done=0,
            progress_total=None,
            progress_item=None,
            error=None,
            updated_at=utcnow(),
        )
    )
    session.commit()
    if result.rowcount == 0:
        return None
    job = session.get(ImportJob, job_id)
    if job is not None:
        session.refresh(job)
    return job


def run_job(
    session: Session,
    job_id: uuid.UUID,
    importers: dict[ImportKind, Importer],
    musicbrainz: MusicBrainz,
    settings: Settings,
    retry_later: Callable[[str], None] | None = None,
    popularity: Popularity = NO_POPULARITY,
) -> JobState | None:
    """Run a queued job to ``needs_review``, ``done`` or ``failed``; returns the new state
    (None if the job was not queued).

    ``retry_later`` is called, after the job's last commit, with the reason when a
    service that could not be asked for now held the run up (``unavailable_reason``):
    the caller may run the job again later (``ep.jobs.tasks``). ``popularity``: what
    decides between candidates nothing else tells apart (``ep.metadata.popularity``)."""
    job = claim(session, job_id)
    if job is None:
        return None
    ctx = JobContext(session, job, musicbrainz, settings, popularity)
    error: Exception | None = None
    try:
        ctx.load_answers()
        ctx.log("started" if not ctx.answers else f"started with {len(ctx.answers)} answer(s)")
        importer = importers[job.kind]
        ctx.relayed = importer.relayed
        ctx.proxy()  # waits for a client before doing anything, if it needs one
        proposal = importer.build(ctx)
        match_proposal(ctx, proposal)
        if _stop_for_review(ctx, proposal):
            return job.state
        _download(ctx, importer, proposal)
        if _stop_for_review(ctx, proposal):
            return job.state
        ctx.set_state(JobState.applying)
        ctx.stage(JobStage.apply)
        ctx.in_transaction = True
        summary = apply_proposal(ctx, importer, proposal)
        job.proposal = proposal.model_dump(mode="json")  # with the downloads' final paths
        job.state, job.stage = JobState.done, None
        ctx.log(summary)
        if waiting := proposal.open_issues():
            # Only non-blocking issues are open (optional tracks, failed downloads):
            # applied without them, back in the inbox.
            job.state = JobState.needs_review
            ctx.log(f"applied; needs review: {len(waiting)} open issue(s) left out for now")
        session.commit()
    except WaitingForProxy as e:
        _wait_for_proxy(ctx, job_id, e)
        return session.get_one(ImportJob, job_id).state
    except JobCancelled:
        session.rollback()
        job = session.get_one(ImportJob, job_id)
        job.stage, job.progress_item = None, None
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(settings.library_dir, job_id)
    except Exception as e:  # the job fails; it stays in the inbox for a retry
        error = e
        _fail(ctx, job_id, e)
    else:
        # Failed downloads keep their partial files for the retry.
        if not any(i.kind is IssueKind.download_failed for i in proposal.open_issues()):
            discard_work(settings.library_dir, job_id)
    job = session.get_one(ImportJob, job_id)
    if retry_later is not None and (reason := unavailable_reason(ctx, job, error)):
        retry_later(reason)
    return job.state


def unavailable_reason(ctx: JobContext, job: ImportJob, error: Exception | None) -> str | None:
    """Why the run is worth repeating later by itself, if it is: it failed because
    MusicBrainz could not be asked for now (``MusicBrainzUnavailable``), it left
    something out for that reason (``JobContext.left_out``), or something could not be
    fetched (an open ``fetch_failed`` issue: the network, a server error, a bot check).
    None otherwise, and for a job that did not end ``failed``, ``needs_review`` or
    ``done`` (cancelled)."""
    if job.state not in (JobState.failed, JobState.needs_review, JobState.done):
        return None
    if job.state is JobState.failed:
        cause: BaseException | None = error
        while cause is not None:
            if isinstance(cause, MusicBrainzUnavailable):
                return f"failed: {cause}"
            cause = cause.__cause__
        return None
    if ctx.left_out:
        return f"{len(ctx.left_out)} MusicBrainz lookup(s) left out ({ctx.left_out[0]}, ...)"
    proposal = Proposal.model_validate(job.proposal) if job.proposal is not None else None
    for issue in proposal.open_issues() if proposal is not None else []:
        if issue.kind is IssueKind.fetch_failed:
            return f"{issue.subject.label} could not be fetched"
    return None


def _stop_for_review(ctx: JobContext, proposal: Proposal) -> bool:
    proposal.issues = ctx.issues
    ctx.job.proposal = proposal.model_dump(mode="json")
    if blocking := proposal.blocking_issues():
        ctx.set_state(JobState.needs_review)
        ctx.log(f"needs review: {len(blocking)} open issue(s)")
        return True
    ctx.save()
    return False


def _wait_for_proxy(ctx: JobContext, job_id: uuid.UUID, reason: WaitingForProxy) -> None:
    """Park the job until an EP client connects to the relay (``ep.relay``; the relay
    queues ``waiting_for_proxy`` jobs again then: ``ep.jobs.tasks.release_waiting_jobs``).
    Its work directory stays: finished downloads are reused, partial ones resumed. Not
    while applying (no relayed requests then)."""
    session = ctx.session
    session.rollback()
    result = session.exec(
        update(ImportJob)
        .where(col(ImportJob.id) == job_id, col(ImportJob.state) == JobState.running)
        .values(
            state=JobState.waiting_for_proxy,
            stage=None,
            progress_item=None,
            updated_at=utcnow(),
        )
    )
    session.commit()
    job = session.get_one(ImportJob, job_id, populate_existing=True)
    if result.rowcount == 0:  # cancelled meanwhile
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(ctx.settings.library_dir, job_id)
        return
    job.log = [*job.log, _entry(LogLevel.info, f"{reason}: waiting for proxy")]
    session.commit()


def _fail(ctx: JobContext, job_id: uuid.UUID, error: Exception) -> None:
    session = ctx.session
    log = list(ctx.job.log) if ctx.in_transaction else None
    session.rollback()
    for action in reversed(ctx.rollback_actions):
        try:
            action()
        except OSError as e:
            log = [*(log or ctx.job.log), _entry(LogLevel.warning, f"undo failed: {e}")]
    job = session.get_one(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if log is not None:  # entries written in the failed apply transaction
        job.log = log
    if job.state is JobState.dismissed:  # cancelled while it went wrong: stays cancelled
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(ctx.settings.library_dir, job_id)
        return
    message = str(error) if isinstance(error, ImportFailed) else f"{type(error).__name__}: {error}"
    job.state, job.error = JobState.failed, message
    job.log = [*job.log, _entry(LogLevel.error, message)]
    if not isinstance(error, ImportFailed):
        trace = "".join(traceback.format_exception(error, limit=-5))
        job.log = [*job.log, _entry(LogLevel.error, trace)]
    session.commit()


def _entry(level: LogLevel, message: str) -> dict:
    return LogEntry(at=utcnow(), level=level, message=message).model_dump(mode="json")
