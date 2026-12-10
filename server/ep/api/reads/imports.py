"""Import jobs as responses: summaries (what is imported, its progress, its first
issue, what the user can do), the full job with its log and proposal."""

import uuid
from collections.abc import Sequence
from urllib.parse import urlencode

from sqlmodel import Session, col, select

from ep import API_PREFIX
from ep.api.entities import entity_reads
from ep.api.schemas import (
    CreatedCountsRead,
    ImportCountsRead,
    ImportJobRead,
    ImportJobSummary,
    ImportStep,
    IssueBriefRead,
    JobAction,
    ProgressRead,
)
from ep.entities import load_entities
from ep.importers.proposal import (
    IssueKind,
    LogEntry,
    Proposal,
    TargetKind,
    UrlCover,
    credit_name,
)
from ep.models import EntityType, ImportJob, ImportKind, JobStage, JobState
from ep.models.operations import CANCELLABLE, DISMISSABLE, RETRYABLE, REVIEWABLE
from ep.settings import Settings
from ep.urls import classify


def job_proposal(job: ImportJob) -> Proposal | None:
    return Proposal.model_validate(job.proposal) if job.proposal is not None else None


_STEPS = {
    JobStage.fetch: ImportStep.metadata,
    JobStage.resolve: ImportStep.metadata,
    JobStage.match: ImportStep.matching,
    JobStage.propose: ImportStep.matching,
    JobStage.download: ImportStep.downloading,
    JobStage.apply: ImportStep.applying,
}
# Issues a retry tries again.
_FAILURES = frozenset(
    {
        IssueKind.download_failed,
        IssueKind.unreadable_file,
        IssueKind.fetch_failed,
        IssueKind.unexpected_response,
    }
)
_ACTIVE = (JobState.running, JobState.applying, JobState.queued)


def progress_read(job: ImportJob) -> ProgressRead:
    fraction = None
    if job.progress_total:
        done = job.progress_done + (job.progress_item or 0.0)
        fraction = min(done / job.progress_total, 1.0)
    return ProgressRead(
        stage=job.stage,
        step=_STEPS.get(job.stage) if job.stage else None,
        done=job.progress_done,
        total=job.progress_total,
        fraction=fraction,
    )


def _title(proposal: Proposal | None) -> tuple[str | None, str | None]:
    """What is imported: the release, the loose track or the radio episode, and its
    artist credit (the show for an episode)."""
    if proposal is None:
        return None, None
    if proposal.radio is not None:
        return proposal.radio.episode.name, proposal.radio.show.name
    for release in proposal.releases:
        if release.target.kind is not TargetKind.skip:
            return release.title, credit_name(release.credit)
    tracks = [t for t in proposal.loose_tracks if t.target.kind is not TargetKind.skip]
    if tracks:
        return tracks[0].title, credit_name(tracks[0].credit)
    return None, None


def _cover_url(proposal: Proposal | None) -> str | None:
    if proposal is None:
        return None
    if proposal.radio is not None:
        image = proposal.radio.episode.image or proposal.radio.show.image
        return image.url if image is not None else None
    for release in proposal.releases:
        if isinstance(release.cover, UrlCover):
            return release.cover.url
    return None


def _conflict_id(proposal: Proposal | None) -> uuid.UUID | None:
    for issue in proposal.open_issues() if proposal else []:
        if issue.kind is IssueKind.release_conflict and issue.candidates:
            return issue.candidates[0].id
    return None


def _queue_order(session: Session) -> list[uuid.UUID]:
    """Active jobs in the order the worker takes them: the running one, then queued
    ones by when they were queued (their last state change)."""
    rows = session.exec(
        select(ImportJob.id, ImportJob.state)
        .where(col(ImportJob.state).in_(_ACTIVE))
        .order_by(col(ImportJob.updated_at), col(ImportJob.id))
    ).all()
    running = [id for id, state in rows if state is not JobState.queued]
    return running + [id for id, state in rows if state is JobState.queued]


def job_summaries(
    session: Session, settings: Settings, jobs: Sequence[ImportJob]
) -> list[ImportJobSummary]:
    """Summaries of jobs (a fixed number of queries)."""
    proposals = {job.id: job_proposal(job) for job in jobs}
    order = _queue_order(session) if any(j.state is JobState.queued for j in jobs) else []
    conflicts = {job.id: _conflict_id(proposals[job.id]) for job in jobs}
    created = {job.id: _created_keys(job) for job in jobs}
    keys = {(EntityType.release_group, i) for i in conflicts.values() if i is not None}
    keys |= {key for job_keys in created.values() for key in job_keys}
    reads = entity_reads(session, load_entities(session, keys).values()) if keys else {}
    summaries = []
    for job in jobs:
        conflict = conflicts[job.id]
        waiting_for = None
        if job.state is JobState.queued and job.id in order:
            position = order.index(job.id)
            waiting_for = order[position - 1] if position > 0 else None
        summaries.append(
            ImportJobSummary(
                **_summary_fields(job, proposals[job.id], settings),
                existing=reads.get(conflict) if conflict else None,
                created_entities=[reads[id] for _, id in created[job.id] if id in reads],
                waiting_for=waiting_for,
            )
        )
    return summaries


def _created_keys(job: ImportJob) -> list[tuple[EntityType, uuid.UUID]]:
    return [
        (EntityType(entity["type"]), uuid.UUID(entity["id"])) for entity in job.created_entities
    ]


def _summary_fields(job: ImportJob, proposal: Proposal | None, settings: Settings) -> dict:
    open_issues = proposal.open_issues() if proposal else []
    actions = []
    if job.state in REVIEWABLE and open_issues:
        actions.append(JobAction.review)
    if job.state in RETRYABLE:
        actions.append(JobAction.retry)
    if job.state in DISMISSABLE:
        actions.append(JobAction.dismiss)
    if job.state in CANCELLABLE:
        actions.append(JobAction.cancel)
    first = next((i for i in open_issues if i.blocking), open_issues[0] if open_issues else None)
    title, subtitle = _title(proposal)
    tracks = proposal.all_tracks() if proposal else []
    link = classify(job.input) if job.kind is not ImportKind.folder else None
    created = job.created or {}
    return {
        "id": job.id,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "kind": job.kind,
        "input": job.input,
        "link_kind": link.link_kind if link else None,
        "repository": job.repository,
        "state": job.state,
        "progress": progress_read(job),
        "error": job.error,
        "title": title,
        "subtitle": subtitle,
        "cover_url": _cover_url(proposal),
        "first_issue": (
            IssueBriefRead(id=first.id, kind=first.kind, message=first.message) if first else None
        ),
        "open_issues": len(open_issues),
        "counts": ImportCountsRead(
            tracks=sum(1 for t in tracks if t.target.kind is not TargetKind.skip),
            failed=sum(1 for i in open_issues if i.kind in _FAILURES),
        ),
        "created": CreatedCountsRead(
            artists=created.get("artist", 0),
            release_groups=created.get("release_group", 0),
            recordings=created.get("recording", 0),
            tracks=created.get("track", 0),
            sources=created.get("source", 0),
            loose_recordings=sum(
                1 for entity in job.created_entities if entity["type"] == EntityType.recording
            ),
        ),
        "actions": actions,
    }


def job_read(session: Session, settings: Settings, job: ImportJob) -> ImportJobRead:
    [summary] = job_summaries(session, settings, [job])
    proposal = job_proposal(job)
    return ImportJobRead(
        **summary.model_dump(),
        log=[LogEntry.model_validate(entry) for entry in job.log],
        proposal=proposal,
        stream_urls={
            track.key: f"{API_PREFIX}/imports/{job.id}/stream?{urlencode({'track_key': track.key})}"
            for track in (proposal.all_tracks() if proposal else [])
            if track.medium_key is not None
        },
    )
