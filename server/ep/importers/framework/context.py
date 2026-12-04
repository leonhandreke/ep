"""What a job and an importer are: the exceptions, the states users can move a job between,
the ``JobContext`` its stages share, the ``Importer`` base class, and recording answers.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath

import httpx2
from sqlalchemy import update
from sqlmodel import Session, col

from ep.importers.framework.paths import default_library_path, job_work_dir
from ep.importers.proposal import (
    Answer,
    Choice,
    IncomingMedium,
    Issue,
    IssueKind,
    LogEntry,
    LogLevel,
    Proposal,
)
from ep.metadata import web
from ep.metadata.musicbrainz import MBArtist, MBRelease, MusicBrainz, MusicBrainzUnavailable
from ep.models import (
    Artist,
    Base,
    ImportJob,
    ImportKind,
    JobStage,
    JobState,
    Recording,
    ReleaseGroup,
    Source,
)
from ep.models.base import utcnow
from ep.repositories import confined_path, uri_of
from ep.settings import Settings


class ImportFailed(Exception):
    """The job cannot go on (input missing, metadata service down): the job fails with
    this message and can be retried."""


class DownloadError(Exception):
    """A pending download failed: becomes a ``download_failed`` issue."""


class JobCancelled(Exception):
    """The user cancelled the running job (``POST /imports/{id}/cancel``)."""


class WaitingForProxy(Exception):
    """The job's requests go through the relay (``ep.relay``) and no EP client is
    connected (any more): the job is waiting for proxy (``waiting_for_proxy``) until one
    connects."""


# Transitions the user can make (the worker makes the others).
REVIEWABLE = frozenset({JobState.needs_review, JobState.failed})
RETRYABLE = frozenset({JobState.needs_review, JobState.failed, JobState.done})
DISMISSABLE = frozenset({JobState.needs_review, JobState.failed})
CANCELLABLE = frozenset({JobState.queued, JobState.running, JobState.waiting_for_proxy})
# Jobs that wait for the user (a decision, or a retry or dismiss): the inbox.
ATTENTION = frozenset({JobState.needs_review, JobState.failed})


class JobContext:
    """What a running job's stages share: the session, the user's answers, the issues
    raised so far, the log and progress, and MusicBrainz results of this run.

    Log and progress are committed at once while the proposal is being built (the
    client polls them); while applying they go into the apply transaction.
    """

    def __init__(
        self, session: Session, job: ImportJob, musicbrainz: MusicBrainz, settings: Settings
    ) -> None:
        self.session = session
        self.job = job
        self.musicbrainz = musicbrainz
        self.settings = settings
        self.answers: dict[str, Answer] = {}
        self.issues: list[Issue] = []
        # MusicBrainz releases fetched in this run, by release MBID.
        self.mb_releases: dict[uuid.UUID, MBRelease] = {}
        # MusicBrainz artists looked up for incoming artists without MBID in this run,
        # by normalised name (None: not found, or the lookup failed).
        self.mb_artists: dict[str, MBArtist | None] = {}
        # What this run left out because a service could not be asked for now
        # (``MusicBrainzUnavailable``): the worker runs the job again later.
        self.left_out: list[str] = []
        # Media whose download, made early while building (``download_early``), failed
        # in this run: medium key -> the error (the download stage raises the issue).
        self.download_errors: dict[str, str] = {}
        self.in_transaction = False
        # Whether the importer's web requests go through the relay when it is on
        # (``Importer.relayed``; set by ``run_job``).
        self.relayed = False
        # Undo actions for files written in the apply transaction (run if it fails).
        self.rollback_actions: list[Callable[[], None]] = []

    def load_answers(self) -> None:
        self.answers = {
            key: Answer.model_validate(value) for key, value in self.job.answers.items()
        }

    @property
    def work_dir(self) -> Path:
        return job_work_dir(self.settings.library_dir, self.job.id)

    def uri_of(self, path: Path) -> str:
        """The ``ep://`` URI of a file in a repository (NotInRepository otherwise)."""
        return uri_of(path, self.settings)

    def local_path(self, uri: str) -> Path:
        """The file of a URI, confined to its repository (``ep.repositories``: InvalidUri,
        NotInRepository)."""
        return confined_path(uri, self.settings)

    def proxy(self) -> str | None:
        """The proxy for the importer's web requests and yt-dlp: the relay's
        (``ep.relay``) for an importer that is ``relayed`` while the relay is on, else
        None (direct). ``WaitingForProxy`` if no client is connected for it."""
        if not (self.relayed and self.settings.relay):
            return None
        from ep.relay import RELAY

        if (url := RELAY.proxy_url()) is None:
            raise WaitingForProxy("no EP client is connected to lend its connection")
        return url

    def check_relay(self) -> None:
        """After a failed request: ``WaitingForProxy`` if it went through the relay and
        the client is gone (rather than an issue the user has to retry)."""
        try:
            self.proxy()
        except WaitingForProxy as e:
            raise WaitingForProxy("the EP client disconnected") from e

    def save(self) -> None:
        """Commit the job's log and progress (not while applying); raise
        ``JobCancelled`` if the job was cancelled meanwhile (the commit reloads it).
        The worker changes the state only with ``set_state``, never through the row, so
        a commit never overwrites a cancel."""
        if not self.in_transaction:
            self.session.commit()
            if self.job.state is JobState.dismissed:
                raise JobCancelled

    def set_state(self, state: JobState) -> None:
        """Move the job to ``state`` and commit, unless it was cancelled meanwhile
        (``JobCancelled``). A conditional update: it waits for a cancel holding the row
        (``POST /imports/{id}/cancel`` locks it) and then sees it."""
        result = self.session.exec(
            update(ImportJob)
            .where(col(ImportJob.id) == self.job.id, col(ImportJob.state) != JobState.dismissed)
            .values(state=state, updated_at=utcnow())
        )
        if result.rowcount == 0:
            self.session.rollback()
            raise JobCancelled
        self.save()

    def log(self, message: str, level: LogLevel = LogLevel.info) -> None:
        entry = LogEntry(at=utcnow(), level=level, message=message)
        self.job.log = [*self.job.log, entry.model_dump(mode="json")]
        self.save()

    def stage(self, stage: JobStage, total: int | None = None) -> None:
        self.job.stage, self.job.progress_done, self.job.progress_total = stage, 0, total
        self.job.progress_item = None
        self.save()

    def advance(self, done: int = 1) -> None:
        self.job.progress_done += done
        self.job.progress_item = None
        self.save()

    def item_progress(self, fraction: float) -> None:
        """How far the item being worked on (a download) is, 0-1."""
        self.job.progress_item = min(max(fraction, 0.0), 1.0)
        self.save()

    def raise_issue(self, issue: Issue) -> Answer | None:
        """Record an issue; return the user's answer to it if there is a valid one. An
        answer that no longer fits (e.g. the candidate it picked is not offered any more)
        is ignored and the issue is open again."""
        answer = self.answers.get(issue.id)
        if answer is not None and not answer_fits(issue, answer, self.session):
            self.log(f"answer to {issue.id} no longer fits; asking again", LogLevel.warning)
            answer = None
        self.issues = [*(i for i in self.issues if i.id != issue.id), issue]
        issue.answer = answer
        return answer

    def waiting(self, key: str) -> bool:
        """Whether an open issue about the incoming item ``key`` is raised: matching
        leaves the item (and what is in it) alone until it is answered."""
        return any(i.subject.key == key and i.answer is None for i in self.issues)

    def unavailable(self, what: str, error: Exception) -> None:
        """Note that ``what`` was left out because of ``error``, if it is a service that
        could not be asked for now (``left_out``)."""
        if isinstance(error, MusicBrainzUnavailable):
            self.left_out.append(what)

    def mb_release(self, mbid: uuid.UUID) -> MBRelease:
        if mbid not in self.mb_releases:
            self.mb_releases[mbid] = self.musicbrainz.get_release(mbid)
        return self.mb_releases[mbid]


# Issues whose ``pick_candidate`` answer may name any library row of the type, not
# only a candidate (the user searched the library for another).
PICK_ANY: dict[IssueKind, type[Base]] = {
    IssueKind.uncertain_artist: Artist,
    IssueKind.uncertain_release_group: ReleaseGroup,
    IssueKind.uncertain_recording: Recording,
}


def answer_fits(issue: Issue, answer: Answer, session: Session | None = None) -> bool:
    """Whether the answer is one of the issue's choices; a picked candidate must be one
    of its candidates or (``PICK_ANY``, given a session) a library row of that type."""
    if answer.choice not in issue.choices or answer.choice is Choice.retry:
        return False
    if answer.choice is Choice.pick_candidate:
        if any(candidate.id == answer.candidate_id for candidate in issue.candidates):
            return True
        model = PICK_ANY.get(issue.kind)
        return (
            model is not None
            and session is not None
            and answer.candidate_id is not None
            and session.get(model, answer.candidate_id) is not None
        )
    return True


@dataclass
class Applied:
    """What applying wrote, by incoming key (for ``Importer.apply``)."""

    release_groups: dict[str, ReleaseGroup] = field(default_factory=dict)
    # Track key -> its recording, and the source that plays it (a file or a slice).
    recordings: dict[str, Recording] = field(default_factory=dict)
    sources: dict[str, Source] = field(default_factory=dict)
    # Medium key -> its file source.
    files: dict[str, Source] = field(default_factory=dict)


class Importer:
    """One import kind. Subclasses implement ``build``; kinds that download also
    ``download`` (those with yt-dlp: ``ep.importers.download.YtDlpImporter``); kinds with
    rows outside the catalogue (radio) also ``apply``."""

    kind: ImportKind
    # The transport of the importer's web requests (covers, pages, APIs): a mock in tests.
    transport: httpx2.BaseTransport | None = None
    # Whether its web requests and yt-dlp go through the relay when it is on
    # (``ep.relay``, ``JobContext.proxy``): Bandcamp and YouTube.
    relayed: bool = False

    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self.transport = transport

    def build(self, ctx: JobContext) -> Proposal:
        """Fetch the input and resolve metadata: the incoming items, with targets set
        where resolving decided them and issues raised through ``ctx.raise_issue``.
        Downloads are only described (``IncomingMedium.download``), not done. Raise
        ``ImportFailed`` if the job cannot go on."""
        raise NotImplementedError

    def download(self, ctx: JobContext, medium: IncomingMedium, directory: Path) -> Path:
        """Download a pending medium into ``directory`` and return the file's path in it.

        ``directory`` belongs to this medium and is kept across failures and runs of the
        job until the download succeeds: it may hold partial files of an earlier attempt,
        to resume or overwrite. The framework then reads the file's facts, reuses the
        file in later runs and moves it into the library on apply. Raise
        ``DownloadError`` on failure."""
        raise NotImplementedError(f"{self.kind} imports do not download")

    def fetch_cover(self, url: str, proxy: str | None = None) -> bytes:
        """The image at a cover URL (``UrlCover``), fetched before applying (through
        ``proxy``, ``JobContext.proxy``); raise ``WebError`` on failure."""
        return web.fetch(url, self.transport, proxy=proxy)

    def library_path(self, proposal: Proposal, medium: IncomingMedium) -> PurePath:
        """Where a downloaded medium goes in the managed library, relative to it and
        without extension: ``Artist/Release Group/NN Title`` for a track of a release,
        ``Artist/Release Group/Release Group`` for a single-file album, ``Artist/Title``
        for a loose track."""
        return default_library_path(proposal, medium)

    def apply(self, ctx: JobContext, proposal: Proposal, applied: Applied) -> None:
        """Write the importer's own rows (e.g. radio episodes), in the apply transaction
        after the catalogue rows and sources."""


def record_answers(job: ImportJob, answers: dict[str, Answer]) -> None:
    """Store answers to the job's issues (validated with ``answer_fits`` by the caller;
    ``retry`` answers clear a stored answer) and queue the job again.

    The answers also go onto the proposal's issues at once, so the job reads with what
    was answered while it waits to run again; the run rebuilds the proposal from the
    stored answers (and opens an issue again if its answer no longer fits)."""
    stored = dict(job.answers)
    for key, answer in answers.items():
        if answer.choice is Choice.retry:
            stored.pop(key, None)
        else:
            stored[key] = answer.model_dump(mode="json")
    job.answers = stored
    if job.proposal is not None:
        proposal = Proposal.model_validate(job.proposal)
        for issue in proposal.issues:
            if issue.id in answers:
                issue.answer = (
                    Answer.model_validate(stored[issue.id]) if issue.id in stored else None
                )
        job.proposal = proposal.model_dump(mode="json")
    requeue(job)


def requeue(job: ImportJob) -> None:
    job.state, job.error = JobState.queued, None
