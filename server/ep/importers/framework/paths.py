"""Where a job's files live: its work directory,
and where a downloaded medium goes in the library.

The library paths (``release_track_path``, ``release_file_path``, ``loose_track_path``,
``library_file``) are built from names alone, so that a file can be put where an import
would put it now from the catalogue as well as from a proposal (``ep.relocate``).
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


def release_dir(credit: str, title: str) -> PurePath:
    """``Artist/Release Group``: the folder of a release's files in the managed library."""
    return PurePath(safe_name(credit), safe_name(title))


def release_file_path(credit: str, title: str) -> PurePath:
    """A release in one file (a single-file album): ``Artist/Release Group/Release Group``."""
    return release_dir(credit, title) / safe_name(title)


def release_track_path(
    credit: str, release_title: str, disc: int, position: int, title: str, several_discs: bool
) -> PurePath:
    """A track of a release: ``Artist/Release Group/NN Title`` (``D-NN Title`` on a
    release with several discs)."""
    number = f"{position:02d}"
    if several_discs:
        number = f"{disc}-{number}"
    return release_dir(credit, release_title) / safe_name(f"{number} {title}")


def loose_track_path(credit: str, title: str) -> PurePath:
    """A track on no release: ``Artist/Title``."""
    return PurePath(safe_name(credit), safe_name(title))


def library_file(library_dir: Path, relative: PurePath, suffix: str, number: int = 1) -> Path:
    """The file ``relative`` (from the functions above, without extension) with
    ``suffix`` in the managed library, `` (number)`` before the suffix from 2 on (the
    second file for the same place is ``Title (2).ext``); ValueError if it would lie
    outside the library."""
    base = library_dir / relative
    if not base.resolve().is_relative_to(library_dir.resolve()) or relative.is_absolute():
        raise ValueError(f"library path {relative} is outside the library")
    if number == 1:
        return base.with_name(base.name + suffix)
    return base.with_name(f"{base.name} ({number}){suffix}")


def default_library_path(proposal: Proposal, medium: IncomingMedium) -> PurePath:
    for release in proposal.releases:
        tracks = [t for t in release.tracks if t.medium_key == medium.key]
        if not tracks:
            continue
        credit = credit_name(release.credit)
        if len(tracks) > 1 or tracks[0].start_ms or tracks[0].end_ms:
            return release_file_path(credit, release.title)
        [track] = tracks
        several_discs = len({t.disc for t in release.tracks}) > 1
        return release_track_path(
            credit, release.title, track.disc, track.position, track.title, several_discs
        )
    for track in proposal.loose_tracks:
        if track.medium_key == medium.key:
            return loose_track_path(credit_name(track.credit), track.title)
    return PurePath("_unsorted", safe_name(medium.key))
