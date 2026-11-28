"""The import pipeline shared by every importer: fetch → resolve → match → proposal → apply.

An importer (``Importer``) fetches its input and resolves metadata into a ``Proposal``
(``build``), and, for kinds that download, downloads one medium (``download``). The
framework does the rest, identically for every kind:

- ``match_proposal``: maps incoming release groups, tracks and artists to the library
  with ``ep.matching`` (auto match, new, or an issue for the user). Releases resolved to
  MusicBrainz are matched too: by MBID, else against library rows without an MBID
  (which gain it on apply), and so are their artists. An incoming artist without an
  MBID is first looked up in MusicBrainz (``ep.importers.artist_lookup``, by a title
  it is credited on): found, it takes the MBID, so it matches the library by MBID (or
  a row without MBID by name, which gains it) and never a homonym with another MBID.
  Lookups are cached for the run; a MusicBrainz error is logged and ends lookups for
  the run, and the artists are matched by name. An issue offers its choices most
  likely first (``issue_choices``);
- ``run_job``: the job state machine. A job with open (blocking) issues stops at
  ``needs_review``; answers (``record_answers``) re-run it from the start, each stage
  consulting the answers by issue id, until nothing is open. Then it downloads and
  applies. Issues about ``optional`` tracks (radio tracklist entries), failed downloads
  and unreadable files do not block: the job applies without what they concern and
  stays in ``needs_review`` until they are answered (re-running it then adds it;
  everything else is reused);
- downloads (``_download``): cover URLs are fetched (``Importer.fetch_cover``) and
  each pending medium is downloaded into its own work
  directory of the job (``job_work_dir``), which survives failures and re-runs: a
  finished download is reused, a partial one is handed to the importer again (to resume
  or overwrite). A medium whose origin is already a source is not downloaded again. The
  work directory is removed when the job is done or dismissed;
- ``apply_proposal``: writes the catalogue rows, sources and cover in the job's single
  transaction, moving downloads to their place in the managed library
  (``Importer.library_path``), then the importer's own rows (``Importer.apply``).
  Idempotent: rows are reused by MBID, sources by location. Files written while
  applying are removed again if the transaction fails.

State machine::

    queued → running → needs_review ─(review / retry)→ queued
                     → applying → done ─(retry: creates nothing new)→ queued
                                → needs_review (optional tracks still open)
                     → failed ─(retry / review)→ queued
    queued, needs_review, failed ─(dismiss)→ dismissed

Jobs leave the inbox only as ``done`` or ``dismissed``. Any exception while running
makes the job ``failed`` with the error and a traceback in its log.
"""

import traceback
import uuid

from sqlalchemy import update
from sqlmodel import Session, col

from ep.importers.framework._common import credit_name, mb_credit, release_label, track_label
from ep.importers.framework.apply import apply_proposal
from ep.importers.framework.context import (
    ATTENTION,
    CANCELLABLE,
    DISMISSABLE,
    PICK_ANY,
    RETRYABLE,
    REVIEWABLE,
    Applied,
    DownloadError,
    Importer,
    ImportFailed,
    JobCancelled,
    JobContext,
    answer_fits,
    record_answers,
    requeue,
)
from ep.importers.framework.downloads import (
    _download,
    fetch_image,
    fetch_incoming_image,
    sha256_file,
)
from ep.importers.framework.issues import existing
from ep.importers.framework.match import match_proposal
from ep.importers.framework.paths import discard_stale_work, discard_work, job_work_dir, safe_name
from ep.importers.proposal import IncomingArtist, IssueKind, LogEntry, LogLevel, Proposal
from ep.metadata.musicbrainz import MusicBrainz
from ep.models import ImportJob, ImportKind, JobStage, JobState
from ep.models.base import utcnow
from ep.settings import Settings

# Running a job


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
) -> JobState | None:
    """Run a queued job to ``needs_review``, ``done`` or ``failed``; returns the new state
    (None if the job was not queued)."""
    job = claim(session, job_id)
    if job is None:
        return None
    ctx = JobContext(session, job, musicbrainz, settings)
    try:
        ctx.load_answers()
        ctx.log("started" if not ctx.answers else f"started with {len(ctx.answers)} answer(s)")
        importer = importers[job.kind]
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
    except JobCancelled:
        session.rollback()
        job = session.get_one(ImportJob, job_id)
        job.stage, job.progress_item = None, None
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(settings.library_dir, job_id)
    except Exception as e:  # the job fails; it stays in the inbox for a retry
        _fail(ctx, job_id, e)
    else:
        # Failed downloads keep their partial files for the retry.
        if not any(i.kind is IssueKind.download_failed for i in proposal.open_issues()):
            discard_work(settings.library_dir, job_id)
    return session.get_one(ImportJob, job_id).state


def _stop_for_review(ctx: JobContext, proposal: Proposal) -> bool:
    proposal.issues = ctx.issues
    ctx.job.proposal = proposal.model_dump(mode="json")
    if blocking := proposal.blocking_issues():
        ctx.set_state(JobState.needs_review)
        ctx.log(f"needs review: {len(blocking)} open issue(s)")
        return True
    ctx.save()
    return False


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


# Downloads


# Review


# Matching


# Applying


# File facts


__all__ = [
    "ATTENTION",
    "CANCELLABLE",
    "DISMISSABLE",
    "PICK_ANY",
    "RETRYABLE",
    "REVIEWABLE",
    "Applied",
    "DownloadError",
    "ImportFailed",
    "Importer",
    "IncomingArtist",
    "JobCancelled",
    "JobContext",
    "answer_fits",
    "apply_proposal",
    "credit_name",
    "discard_stale_work",
    "discard_work",
    "existing",
    "fetch_image",
    "fetch_incoming_image",
    "job_work_dir",
    "match_proposal",
    "mb_credit",
    "record_answers",
    "release_label",
    "requeue",
    "run_job",
    "safe_name",
    "sha256_file",
    "track_label",
]
