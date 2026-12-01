"""What a song's stream is: the file facts of ``ep.playback`` results as Subsonic shows them,
and the container a time range of a file is cut into (``ep.subsonic.stream``).

A playback of a whole file streams the file as it is. A time range (a track of a
single-file album, a radio entry) is cut out with ffmpeg without re-encoding
(``-c copy``) into a container that can be written as a stream and says the cut's
length: the codec decides which (``transmux_format``). A copied cut starts at a packet
boundary: Opus up to half a second early.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from sqlmodel import Session, col

from ep.models import Recording, Source
from ep.playback import Playback, Resolved, playabilities_of, resolve_where_flagged
from ep.settings import Settings


@dataclass(frozen=True)
class TransmuxFormat:
    # ffmpeg's muxer name, the media type and file extension of its output.
    muxer: str
    media_type: str
    suffix: str


_TRANSMUX = {
    "mp3": TransmuxFormat("mp3", "audio/mpeg", "mp3"),
    "aac": TransmuxFormat("adts", "audio/aac", "aac"),
    # Ogg FLAC: a raw FLAC stream's header would keep the whole file's length (ffmpeg
    # cannot go back to rewrite it in a pipe).
    "flac": TransmuxFormat("ogg", "audio/ogg", "oga"),
    "opus": TransmuxFormat("ogg", "audio/ogg", "opus"),
    "vorbis": TransmuxFormat("ogg", "audio/ogg", "ogg"),
}
# Anything else (ALAC, PCM, a file not probed): Matroska takes every codec.
_MATROSKA = TransmuxFormat("matroska", "audio/x-matroska", "mka")


def transmux_format(codec: str | None) -> TransmuxFormat:
    return _TRANSMUX.get(codec or "", _MATROSKA)


def is_whole_file(playback: Playback) -> bool:
    return playback.start_ms == 0 and playback.end_ms is None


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


def media_of(playback: Playback | None, file: Source | None) -> Media | None:
    """The stream of ``playback`` (``file``: the file source it plays, for its facts)."""
    if playback is None:
        return None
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
    result: dict[uuid.UUID, Media | None] = {}
    for id, playability in playabilities_of(recordings, resolved, settings).items():
        playback = playability.playback
        result[id] = media_of(playback, files.get(playback.file_source_id) if playback else None)
    return result


def source_media(
    session: Session, source_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Media | None]:
    """How each source plays (a radio slice, an episode file), as a stream."""
    ids = set(source_ids)
    if not ids:
        return {}
    resolved = resolve_where_flagged(session, col(Source.id).in_(ids))
    files = _files(resolved)
    return {
        found.source.id: media_of(
            found.playback,
            files.get(found.playback.file_source_id) if found.playback else None,
        )
        for found in resolved
    }
