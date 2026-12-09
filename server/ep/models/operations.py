"""Operations: import jobs and repository state (see docs/history/backend.md, "Operations").

An ``import_job`` is one run of an importer (``ep.importers``) over one input (a folder's
``ep://`` URI, or a URL). It is also an entry of the user's decision inbox: a job with a
problem stays in ``needs_review`` or ``failed`` with its issues in ``proposal`` until it
is completed or explicitly dismissed. The job queue itself (Procrastinate, ``ep.jobs``)
only carries "run import job <id>"; everything the user sees is here.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field

from ep.models.base import Base
from ep.models.catalogue import enum_column


class ImportKind(StrEnum):
    folder = "folder"
    bandcamp = "bandcamp"
    youtube = "youtube"
    nts = "nts"
    mixcloud = "mixcloud"


class JobState(StrEnum):
    # Waiting for the worker.
    queued = "queued"
    # Fetching, resolving metadata, matching: building the proposal.
    running = "running"
    # A Bandcamp or YouTube job with the relay on (``ep.relay``), and no EP client
    # connected to lend its connection: queued again when one connects.
    waiting_for_proxy = "waiting_for_proxy"
    # The proposal has open issues: waiting for the user's answers.
    needs_review = "needs_review"
    # Writing the proposal to the library (one transaction).
    applying = "applying"
    done = "done"
    # Stopped by an error (``error``); can be retried.
    failed = "failed"
    # Removed from the inbox by the user.
    dismissed = "dismissed"


# Transitions the user can make (the worker makes the others).
REVIEWABLE = frozenset({JobState.needs_review, JobState.failed})
RETRYABLE = frozenset({JobState.needs_review, JobState.failed, JobState.done})
DISMISSABLE = frozenset({JobState.needs_review, JobState.failed})
CANCELLABLE = frozenset({JobState.queued, JobState.running, JobState.waiting_for_proxy})
# Jobs that wait for the user (a decision, or a retry or dismiss): the inbox.
ATTENTION = frozenset({JobState.needs_review, JobState.failed})


class JobStage(StrEnum):
    """The pipeline stage a job is in (or stopped in), for progress."""

    fetch = "fetch"
    resolve = "resolve"
    match = "match"
    propose = "propose"
    download = "download"
    apply = "apply"


class ImportJob(Base, table=True):
    __tablename__ = "import_job"
    __table_args__ = (
        # The inbox: jobs by state.
        sa.Index("ix_import_job_state", "state"),
        # "Is this folder already queued or imported" (the watcher).
        sa.Index("ix_import_job_kind_input", "kind", "input"),
    )

    kind: ImportKind = Field(sa_type=enum_column(ImportKind))
    # ``folder``: the directory's ``ep://`` URI (``ep.repositories``); a URL for the others.
    input: str
    state: JobState = Field(default=JobState.queued, sa_type=enum_column(JobState))
    stage: JobStage | None = Field(default=None, sa_type=enum_column(JobStage))
    # Items of the current stage done so far, out of ``progress_total`` (if known).
    progress_done: int = 0
    progress_total: int | None = None
    # How far the item being worked on is (a download), 0-1; null if not known.
    progress_item: float | None = None
    # The repository whose watcher (or scan) queued the job; null: queued by hand.
    # Indexed: a repository's jobs. Not a foreign key: repositories are configured.
    repository: str | None = Field(default=None, index=True)
    # Rows applying created, by table name (``artist``, ``recording``, ...).
    created: dict[str, int] = Field(default_factory=dict, sa_type=JSONB)
    # The artists, release groups and loose recordings (on no track) applying created,
    # as ``{"type": EntityType, "id": UUID}``: release groups, then recordings, then
    # artists, each in the order created.
    created_entities: list[dict[str, str]] = Field(
        default_factory=list, sa_type=JSONB, sa_column_kwargs={"server_default": "[]"}
    )
    # ``ep.importers.proposal.Proposal`` as JSON: what applying will do, and the issues.
    proposal: dict[str, Any] | None = Field(default=None, sa_type=JSONB)
    # The user's answers to issues: issue id -> ``ep.importers.proposal.Answer`` as JSON.
    answers: dict[str, Any] = Field(default_factory=dict, sa_type=JSONB)
    # Append-only list of ``ep.importers.proposal.LogEntry`` as JSON.
    log: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSONB)
    error: str | None = None


class RepositoryState(Base, table=True):
    """What EP keeps about a configured repository (``ep.repositories``); the
    configuration itself is in the settings. A row is made when the watcher first
    watches the repository."""

    __tablename__ = "repository_state"

    name: str = Field(unique=True)
    # Folders that last changed before this are not imported automatically (only by
    # an explicit scan): watching a repository does not import what is already there.
    baseline_at: datetime = Field(sa_type=sa.DateTime(timezone=True))
