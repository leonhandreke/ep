"""Radio material in the catalogue: what is radio-only, and deleting episodes.

A recording is *radio-only* when it is known only from radio tracklists: it appears in
one (a ``radio_episode_track`` points at it), it is not a track of any release group,
and every one of its sources is a tracklist entry's slice. An artist is radio-only when
it is credited on no release group, is credited on at least one recording and all its
recordings are radio-only. (The "appears in one" and "at least one" conditions keep
hand-made rows without sources from counting as radio-only.) Browse lists and
``/search`` hide radio-only rows unless ``include_radio_only`` is set. Both are SQL
expressions (correlated ``EXISTS``), computed in the query, never stored.

Playback (``ep.playback.playabilities``) prefers a library source to a radio slice.
``GET /artists``, ``/artists/{id}/recordings`` and ``/search`` use ``visible_artists`` and
``visible_recordings``. Cost of the filter (synthetic 70k artists, 560k recordings, 110k
tracklist entries): ``/artists`` first page 3 ms (index on the browse order), but ~1 s at
offset 40000 (each skipped artist is tested); ``/search`` adds up to ~1 s when a query
hits tens of thousands of rows.
"""

import uuid
from collections.abc import Iterable
from pathlib import Path

from pydantic import MISSING
from sqlalchemy import ColumnElement, and_, exists
from sqlalchemy.orm import Mapped, aliased
from sqlmodel import Session, col, select

from ep import covers
from ep.credits import delete_artist_credit_if_unused
from ep.external_ids import delete_external_ids
from ep.models import (
    Artist,
    ArtistCreditName,
    EntityType,
    PlaylistItem,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
)
from ep.notes.store import annotated, delete_annotations


def radio_only_recording(
    recording_id: Mapped[uuid.UUID] | ColumnElement[uuid.UUID],
) -> ColumnElement[bool]:
    """SQL: the recording with this id (a column of the enclosing query) is radio-only."""
    radio_slice = aliased(RadioEpisodeTrack)
    in_radio = exists().where(col(RadioEpisodeTrack.recording_id) == recording_id)
    has_track = exists().where(col(Track.recording_id) == recording_id)
    other_source = exists().where(
        col(Source.recording_id) == recording_id,
        ~exists().where(col(radio_slice.source_id) == col(Source.id)),
    )
    return and_(in_radio, ~has_track, ~other_source)


def radio_only_artist(
    artist_id: Mapped[uuid.UUID] | ColumnElement[uuid.UUID],
) -> ColumnElement[bool]:
    """SQL: the artist with this id (a column of the enclosing query) is radio-only."""
    credits = (
        select(ArtistCreditName.artist_credit_id)
        .where(col(ArtistCreditName.artist_id) == artist_id)
        .correlate_except(ArtistCreditName)  # nested in EXISTS: correlate to the artist
    )
    recording = aliased(Recording)
    has_release_group = exists().where(col(ReleaseGroup.artist_credit_id).in_(credits))
    has_recording = exists().where(col(recording.artist_credit_id).in_(credits))
    other_recording = exists().where(
        col(recording.artist_credit_id).in_(credits), ~radio_only_recording(col(recording.id))
    )
    return and_(~has_release_group, has_recording, ~other_recording)


def visible_recordings(include_radio_only: bool) -> ColumnElement[bool] | None:
    """A filter on ``Recording`` for browse lists (None: no filter)."""
    return None if include_radio_only else ~radio_only_recording(col(Recording.id))


def visible_artists(include_radio_only: bool) -> ColumnElement[bool] | None:
    """A filter on ``Artist`` for browse lists (None: no filter)."""
    return None if include_radio_only else ~radio_only_artist(col(Artist.id))


# Deleting


def radio_only_ids(session: Session, recording_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Those of the recordings that are radio-only."""
    ids = set(recording_ids)
    if not ids:
        return set()
    return set(
        session.exec(
            select(Recording.id).where(
                col(Recording.id).in_(ids), radio_only_recording(col(Recording.id))
            )
        ).all()
    )


def delete_unused_recordings(session: Session, recording_ids: Iterable[uuid.UUID]) -> int:
    """Delete those of the recordings that are in no tracklist, on no release group,
    have no source, are in no playlist (as a recording: an item of a radio entry goes
    with the entry) and are not annotated (no note, tag or inbound link:
    ``ep.notes.store.annotated``), with their external IDs, credits and the artists
    left uncredited (unless annotated themselves).

    The rule for recordings that radio created: a radio-only recording lives as long as
    a tracklist entry points at it, or the user wrote about it or put it in a playlist.
    Callers pass the recordings that were radio-only before a change (an entry
    re-pointed, dropped from the station's tracklist, an episode deleted); one that
    gained a track or a source of its own meanwhile stays.
    Returns how many were deleted. Flushes.
    """
    ids = set(recording_ids)
    if not ids:
        return 0
    session.flush()
    unused = session.exec(
        select(Recording).where(
            col(Recording.id).in_(ids),
            ~exists().where(col(RadioEpisodeTrack.recording_id) == col(Recording.id)),
            ~exists().where(col(Track.recording_id) == col(Recording.id)),
            ~exists().where(col(Source.recording_id) == col(Recording.id)),
            ~exists().where(col(PlaylistItem.recording_id) == col(Recording.id)),
            ~annotated(EntityType.recording, col(Recording.id), col(Recording.mbid)),
        )
    ).all()
    for recording in unused:
        _delete_recording(session, recording)
    return len(unused)


def delete_unused_slices(session: Session, source_ids: Iterable[uuid.UUID]) -> None:
    """Delete those of the slices that no tracklist entry plays any more and nothing
    derives from. Flushes."""
    session.flush()
    for source_id in set(source_ids):
        source = session.get(Source, source_id)
        if source is None or source.kind is not SourceKind.slice or source.children:
            continue
        used = select(RadioEpisodeTrack.id).where(RadioEpisodeTrack.source_id == source_id)
        if session.exec(used).first() is None:
            session.delete(source)
    session.flush()


class RangeError(ValueError):
    """A time range an episode track cannot have: the ``field`` at fault, why
    (``str()``), the value given and the kind of error (as in a 422's ``type``)."""

    def __init__(self, field: str, message: str, value: object, type: str) -> None:
        super().__init__(message)
        self.field, self.value, self.type = field, value, type


def change_episode_track(
    session: Session,
    track: RadioEpisodeTrack,
    recording_id: uuid.UUID | MISSING | None = MISSING,
    start_ms: int | MISSING = MISSING,
    end_ms: int | MISSING | None = MISSING,
    offset_is_estimate: bool | MISSING = MISSING,
) -> None:
    """Re-point an episode track to another recording (an existing one, or None) and/or
    change its time range within the episode (``MISSING``: as it is). The track's slice
    follows: it plays the new recording, and its range is the track's. A track without
    a slice gets one when a range is given (``RangeError`` if the episode has no file or
    no ``start_ms`` is given). A new range is no estimate unless ``offset_is_estimate``
    says so. The previous recording is deleted if it was radio-only and no episode track
    plays it any more (``delete_unused_recordings``)."""
    replaced: set[uuid.UUID] = set()
    if recording_id is not MISSING and recording_id != track.recording_id:
        if track.recording_id is not None:
            replaced = radio_only_ids(session, [track.recording_id])
        track.recording_id = recording_id
        if track.source is not None:
            track.source.recording_id = recording_id
    if start_ms is not MISSING or end_ms is not MISSING:
        slice_ = track.source or _new_slice(session, track, start_ms)
        if start_ms is not MISSING:
            slice_.start_ms = start_ms
        if end_ms is not MISSING:
            slice_.end_ms = end_ms
        if slice_.end_ms is not None and slice_.end_ms <= (slice_.start_ms or 0):
            raise RangeError("end_ms", "must be after start_ms", slice_.end_ms, "value_error")
        slice_.duration_ms = slice_.end_ms - (slice_.start_ms or 0) if slice_.end_ms else None
        if offset_is_estimate is MISSING:
            track.offset_is_estimate = False
    if offset_is_estimate is not MISSING:
        track.offset_is_estimate = offset_is_estimate
    delete_unused_recordings(session, replaced)


def _new_slice(session: Session, track: RadioEpisodeTrack, start_ms: int | MISSING) -> Source:
    episode = track.episode
    if episode.source_id is None:
        raise RangeError("start_ms", "the episode has no audio file to slice", None, "value_error")
    if start_ms is MISSING:
        raise RangeError("start_ms", "required for a track without a range", None, "not_found")
    source = Source(
        kind=SourceKind.slice,
        parent_id=episode.source_id,
        recording_id=track.recording_id,
    )
    session.add(source)
    track.source = source
    return source


def delete_episode(
    session: Session,
    episode: RadioEpisode,
    library_dir: Path,
    delete_audio: bool = False,
    protected: Iterable[Path] = (),
) -> list[Path]:
    """Delete an episode with its tracklist, the slices of the episode file, the file
    source and the links it came from (if nothing else derives from them), and the
    recordings only this episode knew (radio-only, in no other episode:
    ``delete_unused_recordings``). Recordings in the library otherwise only lose their
    slice. The audio file only with ``delete_audio``, and only a file EP downloaded
    into the library (``_deletable_audio``; never under ``protected``, the watched
    directories).

    Flushes; the caller commits. Returns the files (audio, the episode's image) to
    delete after the commit.
    """
    session.flush()
    radio_only = radio_only_ids(
        session, (t.recording_id for t in episode.tracks if t.recording_id is not None)
    )
    slice_ids = {t.source_id for t in episode.tracks if t.source_id is not None}
    file = episode.source
    for track in list(episode.tracks):
        session.delete(track)
    episode.source_id = None
    session.flush()
    session.expire(episode, ["tracks"])  # deleted: not again with the episode
    delete_unused_slices(session, slice_ids)
    files: list[Path] = []
    if file is not None:
        files = _delete_file_source(session, file, library_dir, delete_audio, protected)
    delete_unused_recordings(session, radio_only)
    delete_annotations(session, EntityType.radio_episode, episode.id)
    if episode.image_path and Path(episode.image_path).is_relative_to(
        covers.covers_dir(library_dir)
    ):
        files.append(Path(episode.image_path))
    session.delete(episode)
    session.flush()
    return files


def delete_show(
    session: Session,
    show: RadioShow,
    library_dir: Path,
    delete_audio: bool = False,
    protected: Iterable[Path] = (),
) -> list[Path]:
    """Delete a show and its episodes (``delete_episode``). Returns the files to delete
    after the commit."""
    files: list[Path] = []
    for episode in list(show.episodes):
        files += delete_episode(session, episode, library_dir, delete_audio, protected)
    if show.image_path and Path(show.image_path).is_relative_to(covers.covers_dir(library_dir)):
        files.append(Path(show.image_path))
    delete_annotations(session, EntityType.radio_show, show.id)
    session.delete(show)
    session.flush()
    return files


def _deletable_audio(file: Source, library_dir: Path, protected: Iterable[Path]) -> Path | None:
    """The episode file's path if EP may delete it: a ``file`` source EP downloaded
    (``managed``), a regular file (not a symlink) whose real path is inside the library
    directory, and not inside a watched directory (``protected``). Paths are compared
    with symlinks and ``..`` resolved: ``managed`` and ``uri`` can be edited through the
    API."""
    if file.kind is not SourceKind.file or not file.managed or not file.uri:
        return None
    path = Path(file.uri)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        return None
    real = path.resolve()
    library = library_dir.resolve()
    if real == library or not real.is_relative_to(library):
        return None
    if any(real.is_relative_to(directory.resolve()) for directory in protected):
        return None
    return real


def _delete_file_source(
    session: Session, file: Source, library_dir: Path, delete_audio: bool, protected: Iterable[Path]
) -> list[Path]:
    """The episode file source, unless something still derives from it or plays it
    (a slice made by hand), and then its parent links that nothing else derives from."""
    session.refresh(file)
    if file.children or file.recording_id is not None:
        return []
    used = select(RadioEpisode.id).where(RadioEpisode.source_id == file.id)
    if session.exec(used).first() is not None:
        return []
    path = _deletable_audio(file, library_dir, protected) if delete_audio else None
    audio = [path] if path is not None else []
    parent = file.parent
    session.delete(file)
    session.flush()
    while parent is not None:
        session.refresh(parent)
        if parent.children or parent.recording_id is not None:
            break
        grandparent = parent.parent
        session.delete(parent)
        session.flush()
        parent = grandparent
    return audio


def _delete_recording(session: Session, recording: Recording) -> None:
    credit = recording.artist_credit
    artist_ids = [name.artist_id for name in credit.names]
    delete_external_ids(session, EntityType.recording, recording.id)
    delete_annotations(session, EntityType.recording, recording.id)
    session.delete(recording)
    delete_artist_credit_if_unused(session, credit)
    session.flush()
    for artist_id in artist_ids:
        unused = session.exec(
            select(Artist).where(
                Artist.id == artist_id,
                ~exists().where(col(ArtistCreditName.artist_id) == artist_id),
                ~annotated(EntityType.artist, col(Artist.id), col(Artist.mbid)),
            )
        ).first()
        if unused is not None:
            delete_external_ids(session, EntityType.artist, artist_id)
            delete_annotations(session, EntityType.artist, artist_id)
            session.delete(unused)
    session.flush()
