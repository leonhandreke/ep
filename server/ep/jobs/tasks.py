"""Procrastinate tasks, run by the worker (``ep.jobs.worker``).

MusicBrainz is called from here only (and from the API's own MusicBrainz endpoints):
the worker runs one job at a time, and the process-wide rate limiter
(``ep.metadata.musicbrainz.LIMITER``) keeps it at one request per second. Jobs retry
MusicBrainz patiently (``PATIENT``: a busy spell of minutes), the API's endpoints
briefly (``INTERACTIVE``).

A run that a service held up (MusicBrainz busy or down for longer than the client's
retries ride out, a page that could not be fetched: ``run_job``'s ``retry_later``) is
retried by the worker by itself, after ``AUTO_RETRY_DELAYS`` (15 minutes, 1 hour, 4
hours), each logged in the job; after the last one the job waits for the user as
before. An automatic retry does nothing if the job changed since it was scheduled (the
user retried, reviewed or dismissed it: their run counts from the first delay again).

A job whose requests go through the relay (``EP_RELAY``, ``ep.relay``) waits for an EP
client (``waiting_for_proxy``) instead of running without one; ``release_waiting_jobs``
queues them again when a client connects (``ep.main`` hooks it to the relay), and at
worker start when the relay is off.
"""

import uuid
from datetime import datetime

from sqlmodel import Session, col, select

from ep.db import get_engine
from ep.importers.bandcamp import BandcampImporter
from ep.importers.folder import FolderImporter
from ep.importers.framework import RETRYABLE, Importer, requeue, run_job
from ep.importers.mixcloud import MixcloudImporter
from ep.importers.nts import NtsImporter
from ep.importers.proposal import LogEntry, LogLevel
from ep.importers.youtube import YouTubeImporter
from ep.jobs.queue import IMPORT_QUEUE, RUN_IMPORT, app, enqueue_import, schedule_retry
from ep.metadata.musicbrainz import PATIENT, MusicBrainz
from ep.metadata.popularity import NO_POPULARITY, WORKER_CACHE, Popularity, open_popularity
from ep.models import ImportJob, ImportKind, JobState
from ep.models.base import utcnow
from ep.relay import RELAY
from ep.settings import Settings, get_settings

IMPORTERS: dict[ImportKind, Importer] = {
    ImportKind.folder: FolderImporter(),
    ImportKind.bandcamp: BandcampImporter(),
    ImportKind.youtube: YouTubeImporter(),
    ImportKind.nts: NtsImporter(),
    ImportKind.mixcloud: MixcloudImporter(),
}


# Seconds before each automatic retry of a run a service held up.
AUTO_RETRY_DELAYS = (15 * 60, 60 * 60, 4 * 60 * 60)


@app.task(name=RUN_IMPORT, queue=IMPORT_QUEUE)
def run_import(job_id: str, auto_retry: int = 0, stamp: str | None = None) -> None:
    settings = get_settings()
    with (
        Session(get_engine()) as session,
        MusicBrainz(retry=PATIENT) as musicbrainz,
        open_popularity(settings, WORKER_CACHE) as popularity,
    ):
        run_import_job(
            session,
            uuid.UUID(job_id),
            IMPORTERS,
            musicbrainz,
            settings,
            auto_retry,
            stamp,
            popularity,
        )


def run_import_job(
    session: Session,
    job_id: uuid.UUID,
    importers: dict[ImportKind, Importer],
    musicbrainz: MusicBrainz,
    settings: Settings,
    auto_retry: int = 0,
    stamp: str | None = None,
    popularity: Popularity = NO_POPULARITY,
) -> JobState | None:
    """Run a queued job (``run_job``) and schedule its next automatic retry if a
    service held it up. Automatic retry number ``auto_retry`` (``stamp``: the job's
    ``updated_at`` when it was scheduled) first queues the job again, unless the job
    changed since or cannot be retried (then it does nothing and returns None)."""
    if stamp is not None:
        job = session.get(ImportJob, job_id, with_for_update=True)
        if (
            job is None
            or job.state not in RETRYABLE
            or job.updated_at != datetime.fromisoformat(stamp)
        ):
            session.rollback()
            return None
        _log(job, f"retrying automatically ({auto_retry} of {len(AUTO_RETRY_DELAYS)})")
        requeue(job)
        session.commit()

    def retry_later(reason: str) -> None:
        job = session.get_one(ImportJob, job_id)
        if auto_retry >= len(AUTO_RETRY_DELAYS):
            _log(job, f"{reason}; not retried automatically any more", LogLevel.warning)
            session.commit()
            return
        delay = AUTO_RETRY_DELAYS[auto_retry]
        _log(job, f"{reason}; retrying automatically in {delay // 60} minutes")
        session.commit()
        schedule_retry(session, job_id, delay, auto_retry + 1, job.updated_at.isoformat())
        session.commit()

    state = run_job(session, job_id, importers, musicbrainz, settings, retry_later, popularity)
    if state is JobState.waiting_for_proxy and RELAY.connected:
        # A client connected while the job stopped: the relay's release missed it.
        release_waiting_jobs(session, "an EP client is connected")
        return session.get_one(ImportJob, job_id).state
    return state


def release_waiting_jobs(session: Session, reason: str) -> list[uuid.UUID]:
    """Queue the jobs waiting for proxy (for an EP client) again (``reason`` logged in each)."""
    jobs = session.exec(
        select(ImportJob)
        .where(col(ImportJob.state) == JobState.waiting_for_proxy)
        .with_for_update()
    ).all()
    for job in jobs:
        _log(job, f"{reason}: queued again")
        requeue(job)
        enqueue_import(session, job.id)
    session.commit()
    return [job.id for job in jobs]


def _log(job: ImportJob, message: str, level: LogLevel = LogLevel.info) -> None:
    entry = LogEntry(at=utcnow(), level=level, message=message)
    job.log = [*job.log, entry.model_dump(mode="json")]


def recover_interrupted_jobs(session: Session, relay: bool = False) -> list[uuid.UUID]:
    """Queue again the jobs a stopped worker left ``running`` or ``applying`` (an
    interrupted apply was rolled back, so running again is safe), and make sure every
    ``queued`` job has its queue entry (one lost to a failed task would wait forever;
    the queueing lock keeps this from adding a second one). Without the relay
    (``relay``: ``EP_RELAY``), jobs waiting for proxy are queued too: they go
    direct now. For worker start-up, when no job of this (single) worker can be
    running. Returns the jobs re-queued."""
    released = [] if relay else release_waiting_jobs(session, "the relay is off")
    states = [JobState.running, JobState.applying, JobState.queued]
    jobs = session.exec(select(ImportJob).where(col(ImportJob.state).in_(states))).all()
    recovered = []
    for job in jobs:
        interrupted = job.state is not JobState.queued
        if interrupted:
            requeue(job)
        if enqueue_import(session, job.id) or interrupted:
            recovered.append(job.id)
    session.commit()
    return [*released, *recovered]
