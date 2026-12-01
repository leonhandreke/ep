"""The watcher: folder import jobs for new album folders in the watched repositories
(``watched`` in the settings: ``ep.repositories``).

Runs with the import worker (``ep.jobs.worker``) next to the Procrastinate worker: it
only reads the file system and queues jobs, and that way the watcher stops and starts
with the jobs it feeds.

- ``watchfiles`` reports changed paths from file system events (inotify on Linux), or
  by polling every ``watch_poll_seconds`` with ``watch_polling`` (Docker bind mounts on
  macOS drop file system events); their album folders are checked once they have been
  quiet for ``watch_settle_seconds``.
- Every ``watch_rescan_seconds`` all watched repositories are rescanned, which catches
  anything the events or polls missed (and the time the worker was down).

An *album folder* is a directory with audio files in it (a disc folder such as "CD1",
"Disc 2" or "2" counts as part of its parent, unless that is the repository itself). It
is imported automatically when

- it last changed (newest mtime/ctime of the folder and everything in it, hidden entries
  left out) after the repository's ``baseline_at`` (``repository_state``: when the
  watcher first watched it): watching a repository does not import what is already
  there (``POST /repositories/{name}/scan`` does that, on request).
  ctime is what moves when a folder is moved or copied in with its old mtimes
  preserved (checked through the macOS Docker bind mount: ctime and mtime are the
  host's, and changes show at once). It also moves when a file's extended attributes
  change (macOS sets some when a file is opened from the Finder) and a folder's when a
  hidden file is created in it (``.DS_Store``): such a folder counts as changed, which
  only matters if some of its files are not imported (see below);
- it has been quiet for the settle period;
- some of its audio files are not sources yet, and no folder import job for it (or a
  folder above it) was created since it last changed. A dismissed or finished job counts:
  skipped files are not offered again until the folder changes.

"Already imported / already queued" is a query on ``source`` and ``import_job``.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import watchfiles
from sqlalchemy import Engine, exists, func, literal
from sqlmodel import Session, col, select

from ep.importers.folder import AUDIO_EXTENSIONS, album_folder, audio_files
from ep.jobs.queue import create_import
from ep.models import ImportJob, ImportKind, RepositoryState, Source, SourceKind
from ep.models.base import utcnow
from ep.repositories import uri_of
from ep.settings import Settings

logger = logging.getLogger(__name__)

# How often the watcher checks settled folders and the rescan timer (seconds).
TICK_SECONDS = 5.0


def _album_folder(path: Path, root: Path) -> Path:
    """``album_folder`` of a file in the repository ``root``; a disc folder directly in
    the repository is an album folder of its own."""
    folder = album_folder(path, root)
    return path.parent if folder == root else folder


def album_folders(directory: Path, root: Path) -> list[Path]:
    """The album folders at or below ``directory`` (excluding the watch root itself)."""
    return sorted({_album_folder(f, root) for f in audio_files(directory)} - {root})


def last_change(folder: Path) -> datetime:
    """When the folder or anything in it last changed: the newest mtime or ctime of the
    folder and its entries, hidden ones (and what is in them) left out."""
    newest = 0.0
    entries = (
        path
        for path in folder.rglob("*")
        if not any(part.startswith(".") for part in path.relative_to(folder).parts)
    )
    for path in [folder, *entries]:
        stat = path.stat()
        newest = max(newest, stat.st_mtime, stat.st_ctime)
    return datetime.fromtimestamp(newest, UTC)


def needs_import(session: Session, settings: Settings, folder: Path, changed_at: datetime) -> bool:
    uris = [uri_of(path, settings) for path in audio_files(folder)]
    if not uris:
        return False
    imported = session.exec(
        select(func.count())
        .select_from(Source)
        .where(Source.kind == SourceKind.file, col(Source.uri).in_(uris))
    ).one()
    if imported == len(uris):
        return False
    # A job for the folder or a folder above it (the repository's own URI ends in "/").
    covering = func.starts_with(
        literal(uri_of(folder, settings) + "/"), func.rtrim(col(ImportJob.input), "/") + "/"
    )
    queued_since = exists().where(
        col(ImportJob.kind) == ImportKind.folder,
        covering,
        col(ImportJob.created_at) >= changed_at,
    )
    return not session.scalar(select(queued_since))


def folders_to_import(
    session: Session,
    settings: Settings,
    repository: str,
    now: datetime,
    settle: timedelta,
    *,
    under: Path | None = None,
    baseline: datetime | None = None,
) -> list[Path]:
    """Album folders of the repository (or of ``under``, a directory in it) to import
    now: see the module docstring. Without a ``baseline`` (the explicit scan), folders
    however old."""
    root = settings.repositories[repository].path
    folders = []
    for folder in album_folders(under or root, root):
        try:
            changed = last_change(folder)
        except OSError:  # removed while scanning
            continue
        if now - changed < settle:
            continue
        if baseline is not None and changed <= baseline:
            continue
        if needs_import(session, settings, folder, changed):
            folders.append(folder)
    return folders


def queue_folders(
    session: Session, settings: Settings, folders: Iterable[Path], repository: str
) -> list[ImportJob]:
    """Queue folder imports, recording the repository they come from."""
    jobs = []
    for folder in folders:
        job = create_import(session, ImportKind.folder, uri_of(folder, settings))
        job.repository = repository
        jobs.append(job)
    return jobs


def watched_baselines(session: Session, settings: Settings) -> dict[str, datetime]:
    """The watched repositories with their baselines; a repository watched for the first
    time gets the current time (what is in it already is not imported automatically).
    Flushes."""
    names = sorted(name for name, r in settings.repositories.items() if r.watched)
    states = {
        state.name: state
        for state in session.exec(
            select(RepositoryState).where(col(RepositoryState.name).in_(names))
        )
    }
    for name in names:
        if name not in states:
            states[name] = RepositoryState(name=name, baseline_at=utcnow())
            session.add(states[name])
    session.flush()
    return {name: states[name].baseline_at for name in names}


class Watcher:
    """Tracks changed folders between events or polls; ``due`` and ``rescan`` queue the imports."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settle = timedelta(seconds=settings.watch_settle_seconds)
        self.polling = settings.watch_polling
        self.poll_seconds = settings.watch_poll_seconds
        self.rescan_every = timedelta(seconds=settings.watch_rescan_seconds)
        # Changed folder -> the watched repository it is in.
        self.dirty: dict[Path, str] = {}

    def roots(self) -> dict[Path, str]:
        """The watched repositories' directories (those that exist), with their names."""
        return {
            r.path: name
            for name, r in sorted(self.settings.repositories.items())
            if r.watched and r.path.is_dir()
        }

    def changed(self, roots: dict[Path, str], paths: Iterable[Path]) -> None:
        """Note changed (added, modified, deleted) paths under the watched repositories."""
        for path in paths:
            root = next((r for r in roots if path.is_relative_to(r) and path != r), None)
            if root is None:
                continue
            if path.suffix.lower() in AUDIO_EXTENSIONS or not path.is_dir():
                folder = _album_folder(path, root)
            else:
                folder = path
            if folder != root:
                self.dirty[folder] = roots[root]

    def due(self, session: Session, now: datetime) -> list[ImportJob]:
        """Queue imports for changed folders that have settled; commits."""
        baselines = watched_baselines(session, self.settings)
        jobs = []
        for folder, repository in list(self.dirty.items()):
            try:
                if repository not in baselines or now - last_change(folder) < self.settle:
                    if repository not in baselines:
                        del self.dirty[folder]
                    continue
            except OSError:  # gone again
                del self.dirty[folder]
                continue
            del self.dirty[folder]
            folders = folders_to_import(
                session,
                self.settings,
                repository,
                now,
                self.settle,
                under=folder,
                baseline=baselines[repository],
            )
            jobs += queue_folders(session, self.settings, folders, repository)
        session.commit()
        return jobs

    def rescan(self, session: Session, now: datetime) -> list[ImportJob]:
        """Queue imports for every folder of every watched repository that needs one."""
        jobs = []
        for repository, baseline in watched_baselines(session, self.settings).items():
            if self.settings.repositories[repository].path.is_dir():
                folders = folders_to_import(
                    session, self.settings, repository, now, self.settle, baseline=baseline
                )
                jobs += queue_folders(session, self.settings, folders, repository)
            else:
                logger.warning("watched repository %s is missing", repository)
        session.commit()
        return jobs

    # The loop

    async def run(self, engine: Engine) -> None:
        """Watch until cancelled; restarts after errors."""
        while True:
            try:
                await self._watch(engine)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("watcher failed; restarting in %s s", self.poll_seconds)
                await asyncio.sleep(self.poll_seconds)

    async def _watch(self, engine: Engine) -> None:
        next_rescan = utcnow()

        def tick(now: datetime, rescan: bool) -> list[tuple[uuid.UUID, str]]:
            with Session(engine) as session:
                jobs = self.due(session, now)
                if rescan:
                    jobs += self.rescan(session, now)
                return [(job.id, job.input) for job in jobs]

        while True:
            watched = await asyncio.to_thread(self.roots)
            stop = asyncio.Event()
            changes_iter = (
                watchfiles.awatch(
                    *watched,
                    force_polling=self.polling,
                    poll_delay_ms=int(self.poll_seconds * 1000),
                    rust_timeout=int(TICK_SECONDS * 1000),
                    yield_on_timeout=True,
                    stop_event=stop,
                )
                if watched
                else _idle()
            )
            async for changes in changes_iter:
                self.changed(watched, (Path(path) for _, path in changes))
                now = utcnow()
                rescan = now >= next_rescan
                if rescan:
                    next_rescan = now + self.rescan_every
                for job_id, folder in await asyncio.to_thread(tick, now, rescan):
                    logger.info("queued folder import %s for %s", job_id, folder)
                if await asyncio.to_thread(self.roots) != watched:
                    stop.set()
                    break


async def _idle() -> AsyncIterator[set[tuple[watchfiles.Change, str]]]:
    """No directory to watch: wake up every tick to check for watched directories that
    appeared."""
    while True:
        await asyncio.sleep(TICK_SECONDS)
        yield set()
