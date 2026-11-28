"""Where a job's files live: its work directory,
and where a downloaded medium goes in the library.
"""

import re
import shutil
import uuid
from pathlib import Path, PurePath

from sqlmodel import Session, col, select

from ep.importers.framework._common import credit_name
from ep.importers.proposal import IncomingMedium, Proposal
from ep.models import ImportJob, JobState


def job_work_dir(library_dir: Path, job_id: uuid.UUID) -> Path:
    """Where a job keeps its downloads until it is done or dismissed (hidden, so that a
    folder import of the library never picks up a partial download)."""
    return _downloads_dir(library_dir) / str(job_id)


def _downloads_dir(library_dir: Path) -> Path:
    return library_dir / ".downloads"


def discard_work(library_dir: Path, job_id: uuid.UUID) -> None:
    """Remove a job's work directory (downloads not applied); for done or dismissed jobs."""
    shutil.rmtree(job_work_dir(library_dir, job_id), ignore_errors=True)


def discard_stale_work(session: Session, library_dir: Path) -> list[uuid.UUID]:
    """Remove the work directories that ``discard_work`` should have removed (a worker
    stopped first): those of done or dismissed jobs and of jobs that no longer exist.
    For worker start-up. Returns the jobs whose directory was removed."""
    root = _downloads_dir(library_dir)
    found: dict[uuid.UUID, Path] = {}
    for path in root.iterdir() if root.is_dir() else ():
        try:
            found[uuid.UUID(path.name)] = path
        except ValueError:
            continue  # not a job's
    live = session.exec(
        select(ImportJob.id).where(
            col(ImportJob.id).in_(found),
            col(ImportJob.state).not_in([JobState.done, JobState.dismissed]),
        )
    ).all()
    stale = sorted(set(found) - set(live), key=str)
    for job_id in stale:
        discard_work(library_dir, job_id)
    return stale


_UNSAFE = re.compile(r"[\x00-\x1f/\\]")
MAX_NAME_BYTES = 180


def safe_name(text: str) -> str:
    """A file or directory name from metadata: no separators or control characters, no
    leading dot, at most ``MAX_NAME_BYTES`` bytes of UTF-8."""
    name = _UNSAFE.sub("_", text).strip().lstrip(".").strip()
    while len(name.encode()) > MAX_NAME_BYTES:
        name = name[:-1]
    return name.rstrip() or "_"


def default_library_path(proposal: Proposal, medium: IncomingMedium) -> PurePath:
    for release in proposal.releases:
        tracks = [t for t in release.tracks if t.medium_key == medium.key]
        if not tracks:
            continue
        folder = PurePath(safe_name(credit_name(release.credit)), safe_name(release.title))
        if len(tracks) > 1 or tracks[0].start_ms or tracks[0].end_ms:
            return folder / safe_name(release.title)
        [track] = tracks
        number = f"{track.position:02d}"
        if len({t.disc for t in release.tracks}) > 1:
            number = f"{track.disc}-{number}"
        return folder / safe_name(f"{number} {track.title}")
    for track in proposal.loose_tracks:
        if track.medium_key == medium.key:
            return PurePath(safe_name(credit_name(track.credit)), safe_name(track.title))
    return PurePath("_unsorted", safe_name(medium.key))
