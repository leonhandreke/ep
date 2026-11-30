"""Moving a managed file to where an import would put it now (``POST /sources/{id}/move``).

An import names a download after the metadata it had then (``Importer.library_path``:
a YouTube video under its channel and title). Once the catalogue is fixed by hand, the
file can follow: ``plan_move`` computes its place from the catalogue with the import's
own path functions (``ep.importers.framework.paths``), ``move_file`` puts it there.

Where it goes, from what the file plays:

- the file plays one recording (``source.recording_id``): on a release group, the
  track's place, ``Artist/Release Group/NN Title`` (``D-NN`` with several discs; the
  track's title, else the recording's); on none, ``Artist/Title`` (the recording's
  credit and title);
- its slices play recordings (a single-file album): the release group with all of them,
  ``Artist/Release Group/Release Group``;
- several release groups fit: the caller names one (``release_group_id``), else it is
  refused. A file that plays nothing, plays both ways, or is a radio episode's file is
  refused (radio paths come from the episode, not the catalogue).

The artist is the release group's (or recording's) credit as rendered
(``ArtistCredit.name``), names are made safe as on import (``safe_name``, no Unicode
normalisation: names are compared byte for byte), and the extension stays.

Only a ``managed`` ``file`` source in the managed repository moves, and only a regular
file (no symlink) that is there: watched repositories are read-only. A file already in
its place (also one an import numbered, ``Title (2).ext``, beside another file) is left
alone. A target that exists, on disk or as another source's URI, is never replaced: the
move is refused and nothing changes.

The move: (1) the file is copied to its new place (directories created as needed; a
failed copy is removed with the directories it created, nothing else changes); (2) every
reference to it is rewritten and committed: the source's ``uri`` (and any other source
with the same URI), and the media paths of import proposals that name it
(``import_job.proposal``, so that a retried job finds the source); slices
(``parent_id``), radio episodes (``source_id``), preferred sources and playlists refer to
the source by id and need nothing; covers live in ``_covers/`` and yt-dlp writes no
files beside a download, so there is nothing else to move. If the commit fails, the copy
is removed and the old file stays. (3) Only then the old file is removed, and the
directories it leaves empty, up to (never including) the repository's root. If that
fails, the database already names the new file: it is logged and reported, not undone.
Folder jobs keep their ``input`` (the directory they imported, a record of the job).
"""

import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

from sqlmodel import Session, col, select

from ep.importers.framework.paths import (
    library_file,
    loose_track_path,
    release_file_path,
    release_track_path,
)
from ep.models import (
    ImportJob,
    RadioEpisode,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
)
from ep.repositories import (
    InvalidUri,
    NotInRepository,
    confined_path,
    make_uri,
    managed,
    parse_uri,
)
from ep.settings import Settings

log = logging.getLogger(__name__)


class CannotMove(Exception):
    """The file cannot be moved (not managed, not there, not placed by the catalogue, its
    target taken, ...): nothing was changed."""


class UnknownReleaseGroup(ValueError):
    """The release group asked for does not exist or does not hold what the file plays."""


@dataclass
class Move:
    """Where a file source is and where it belongs (equal: already in place)."""

    source: Source
    old_uri: str
    new_uri: str
    old_path: Path
    new_path: Path
    # The repository's directory: empty directories are removed up to it.
    root: Path
    # After ``move_file``: whether the file moved, the import jobs whose proposal named
    # it, and what went wrong removing the old file (it then is still there).
    moved: bool = False
    import_job_ids: list[uuid.UUID] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def in_place(self) -> bool:
        return self.old_uri == self.new_uri


def plan_move(
    session: Session,
    source: Source,
    settings: Settings,
    release_group_id: uuid.UUID | None = None,
) -> Move:
    """Where ``source`` belongs (see the module doc); changes nothing. ``CannotMove`` or
    ``UnknownReleaseGroup``."""
    if source.kind is not SourceKind.file or not source.uri:
        raise CannotMove("only a file source can be moved")
    if not source.managed:
        raise CannotMove("the file is not managed: EP moves only files it downloaded")
    name, repository = managed(settings)
    try:
        if parse_uri(source.uri)[0] != name:
            raise CannotMove(f"the file is not in the managed repository {name!r}")
        old_path = confined_path(source.uri, settings)
    except (InvalidUri, NotInRepository) as e:
        raise CannotMove(str(e)) from None
    if old_path.is_symlink() or not old_path.is_file():
        raise CannotMove(f"no file at {source.uri}")
    root = repository.path
    try:
        relative = _library_path(session, source, release_group_id)
        new_path = library_file(root, relative, old_path.suffix)
    except UnknownReleaseGroup:
        raise
    except ValueError as e:  # outside the library
        raise CannotMove(str(e)) from None
    if _in_place(old_path, new_path, library_file(root, relative, "").name):
        new_path = old_path
    new_uri = make_uri(name, PurePosixPath(new_path.relative_to(root).as_posix()))
    move = Move(source, source.uri, new_uri, old_path, new_path, root)
    if move.in_place:
        return move
    if os.path.lexists(new_path):
        if new_path.exists() and new_path.samefile(old_path):
            raise CannotMove(
                f"{new_uri} differs from {source.uri} only in case or Unicode normalisation,"
                " which this file system ignores"
            )
        raise CannotMove(f"the target exists already: {new_uri}")
    taken = select(Source.id).where(Source.uri == new_uri, Source.id != source.id)
    if session.exec(taken).first() is not None:
        raise CannotMove(f"another source has the target's URI: {new_uri}")
    return move


def move_file(session: Session, move: Move) -> Move:
    """Copy, commit the new references, then remove the old file (see the module doc).
    Commits the session; ``CannotMove`` if the copy fails (nothing changed)."""
    if move.in_place:
        return move
    created = _copy(move.old_path, move.new_path)
    try:
        move.import_job_ids = _rewrite_references(session, move)
        session.commit()
    except BaseException:
        session.rollback()
        move.new_path.unlink(missing_ok=True)
        _remove_created(created)
        raise
    move.moved = True
    try:
        move.old_path.unlink()
    except OSError as e:
        message = f"moved to {move.new_uri}, but {move.old_uri} could not be removed: {e}"
        log.warning(message)
        move.warnings.append(message)
        return move
    _remove_empty_dirs(move.old_path.parent, move.root)
    return move


def _library_path(session: Session, source: Source, release_group_id: uuid.UUID | None) -> PurePath:
    """The file's place relative to the library, without extension."""
    episode = select(RadioEpisode.id).where(RadioEpisode.source_id == source.id)
    if session.exec(episode).first() is not None:
        raise CannotMove("a radio episode's file is placed by its episode, not the catalogue")
    played = {
        child.recording_id
        for child in source.children
        if child.kind is SourceKind.slice and child.recording_id is not None
    }
    if played and source.recording_id is not None:
        raise CannotMove("the file plays a recording and has slices that play others")
    if played:
        release_group = _release_group(session, played, release_group_id)
        if release_group is None:
            raise CannotMove("no release group has every recording the file's slices play")
        return release_file_path(release_group.artist_credit.name, release_group.title)
    if source.recording_id is None:
        raise CannotMove("the file plays no recording")
    recording = session.get(Recording, source.recording_id)
    assert recording is not None
    release_group = _release_group(session, {recording.id}, release_group_id)
    if release_group is None:
        return loose_track_path(recording.artist_credit.name, recording.title)
    track = next(t for t in release_group.tracks if t.recording_id == recording.id)
    return release_track_path(
        release_group.artist_credit.name,
        release_group.title,
        track.disc,
        track.position,
        track.title or recording.title,
        len({t.disc for t in release_group.tracks}) > 1,
    )


def _release_group(
    session: Session, recording_ids: set[uuid.UUID], release_group_id: uuid.UUID | None
) -> ReleaseGroup | None:
    """The release group with tracks of all these recordings: the one asked for, or the
    only one; None if there is none and none was asked for."""
    if release_group_id is not None:
        release_group = session.get(ReleaseGroup, release_group_id)
        if release_group is None:
            raise UnknownReleaseGroup(f"release_group {release_group_id} not found")
        if not recording_ids <= {t.recording_id for t in release_group.tracks}:
            raise UnknownReleaseGroup(
                f"release group {release_group_id} does not have what the file plays"
            )
        return release_group
    tracks = session.exec(select(Track).where(col(Track.recording_id).in_(recording_ids))).all()
    by_group: dict[uuid.UUID, set[uuid.UUID]] = {}
    for track in tracks:
        by_group.setdefault(track.release_group_id, set()).add(track.recording_id)
    fits = sorted((id for id, ids in by_group.items() if ids >= recording_ids), key=str)
    if len(fits) > 1:
        raise CannotMove(
            "the file belongs on several release groups; name one (release_group_id): "
            + ", ".join(map(str, fits))
        )
    return session.get(ReleaseGroup, fits[0]) if fits else None


def _in_place(old: Path, new: Path, base: str) -> bool:
    """``old`` is ``new``, or ``new`` numbered as an import numbers a second file for the
    same place (``library_file``: ``<base> (2).ext``)."""
    if old == new:
        return True
    if old.parent != new.parent:
        return False
    pattern = re.escape(base) + r" \([2-9]\d*\)" + re.escape(old.suffix)
    return re.fullmatch(pattern, old.name) is not None


def _copy(old: Path, new: Path) -> list[Path]:
    """Copy ``old`` to ``new`` (which must not exist), synced to disk; returns the
    directories it created. On failure removes what it wrote and raises ``CannotMove``."""
    created = [d for d in (new.parent, *new.parent.parents) if not d.exists()][::-1]
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        with old.open("rb") as reader, new.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        shutil.copystat(old, new)
        if new.stat().st_size != old.stat().st_size:
            raise OSError(f"copied {new.stat().st_size} of {old.stat().st_size} bytes")
    except FileExistsError:
        _remove_created(created)
        raise CannotMove(f"the target exists already: {new}") from None
    except OSError as e:
        new.unlink(missing_ok=True)
        _remove_created(created)
        raise CannotMove(f"the file could not be copied: {e}") from None
    return created


def _rewrite_references(session: Session, move: Move) -> list[uuid.UUID]:
    """Point everything that names the file by URI at its new place; flushes. Returns
    the import jobs whose proposal changed."""
    for source in session.exec(select(Source).where(Source.uri == move.old_uri)).all():
        source.uri = move.new_uri
    jobs = session.exec(
        select(ImportJob).where(
            col(ImportJob.proposal).contains({"media": [{"path": move.old_uri}]})
        )
    ).all()
    for job in jobs:
        assert job.proposal is not None
        job.proposal = _rewrite_proposal(job.proposal, move.old_uri, move.new_uri)
    session.flush()
    return sorted((job.id for job in jobs), key=str)


def _rewrite_proposal(proposal: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    media = [
        {**medium, "path": new} if medium.get("path") == old else medium
        for medium in proposal.get("media") or []
    ]
    return {**proposal, "media": media}


def _remove_created(created: list[Path]) -> None:
    for directory in reversed(created):
        try:
            directory.rmdir()
        except OSError:
            return


def _remove_empty_dirs(directory: Path, root: Path) -> None:
    """Remove ``directory`` and its parents while they are empty, below ``root``."""
    while directory != root and directory.is_relative_to(root):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent
