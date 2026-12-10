"""What a song's stream is: the file facts of ``ep.playback`` results as Subsonic shows them.

A playback of a whole file streams the file as it is; a time range (a track of a
single-file album, a radio entry) is cut out (``ep.cuts``), in a container its codec
decides (``transmux_format``).
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from sqlmodel import Session, col

from ep.cuts import is_whole_file, transmux_format
from ep.models import Recording, Source
from ep.playback import Playback, Resolved, playabilities_of, resolve_where_flagged
from ep.settings import Settings


@dataclass(frozen=True)
class Media:
    """A song's stream as Subsonic describes it."""

    playback: Playback
    content_type: str
    suffix: str
    duration_ms: int | None
    # Of the whole file only (a cut's size is not known before it is made).
    size: int | None
    bit_rate: int | None
    sample_rate: int | None
    bit_depth: int | None
    channels: int | None


def media_of(playback: Playback | None, files: dict[uuid.UUID, Source]) -> Media | None:
    """The stream of ``playback`` (``files``: the file sources resolved with it, for the
    facts of the one it plays)."""
    if playback is None:
        return None
    file = files.get(playback.file_source_id)
    facts = (
        (file.bit_rate, file.sample_rate, file.bit_depth, file.channels)
        if file is not None
        else (None, None, None, None)
    )
    if is_whole_file(playback):
        suffix = PurePosixPath(playback.uri).suffix.lstrip(".").lower()
        size = file.size if file is not None else None
        return Media(playback, playback.media_type, suffix, playback.file_duration_ms, size, *facts)
    end = playback.end_ms if playback.end_ms is not None else playback.file_duration_ms
    duration = end - playback.start_ms if end is not None else None
    fmt = transmux_format(playback.codec)
    return Media(playback, fmt.media_type, fmt.suffix, duration, None, *facts)


def _files(resolved: Iterable[Resolved]) -> dict[uuid.UUID, Source]:
    return {source.id: source for found in resolved for source in (found.source, *found.ancestors)}


def recording_media(
    session: Session, recordings: Iterable[Recording], settings: Settings
) -> dict[uuid.UUID, Media | None]:
    """How each recording plays (``ep.playback.playabilities``), as a stream."""
    recordings = list(recordings)
    if not recordings:
        return {}
    where = col(Source.recording_id).in_([r.id for r in recordings])
    resolved = resolve_where_flagged(session, where)
    files = _files(resolved)
    return {
        id: media_of(playability.playback, files)
        for id, playability in playabilities_of(recordings, resolved, settings).items()
    }


def source_media(
    session: Session, source_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Media | None]:
    """How each source plays (a radio slice, an episode file), as a stream."""
    ids = set(source_ids)
    if not ids:
        return {}
    resolved = resolve_where_flagged(session, col(Source.id).in_(ids))
    files = _files(resolved)
    return {found.source.id: media_of(found.playback, files) for found in resolved}
