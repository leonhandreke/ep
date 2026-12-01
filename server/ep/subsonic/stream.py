"""``stream``, ``download`` and ``getCoverArt``: files, not envelopes.

A song plays as in the app (``ep.playback``): a library track or recording what its
playability says (the preferred source, a library file, a radio excerpt), an episode its
file, a radio entry its slice. A whole file is sent as it is, with HTTP Range; a time
range of a file (or any song with ``timeOffset``, seconds: the ``transcodeOffset``
extension) is cut out by ffmpeg without re-encoding (``ep.subsonic.media``), streamed
as it is written (no Range, no length). Nothing is transcoded: ``format`` and
``maxBitRate`` are ignored.
"""

import asyncio
import contextlib
import mimetypes
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import Response
from fastapi.responses import FileResponse, StreamingResponse
from sqlmodel import Session

from ep import covers
from ep.models import (
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    ReleaseGroup,
    Source,
    Track,
)
from ep.playback import Playback, playabilities, try_resolve
from ep.repositories import InvalidUri, NotInRepository, confined_path
from ep.settings import Settings
from ep.subsonic.media import is_whole_file, transmux_format
from ep.subsonic.protocol import Kind, Params, invalid, not_found, parse_id

CHUNK = 64 * 1024


def song_playback(session: Session, settings: Settings, song_id: str) -> Playback:
    """What the song plays; "not found" if it does not play here."""
    kind, id = parse_id(song_id, Kind.track, Kind.recording, Kind.episode_song, Kind.episode_track)
    # A library song plays its recording, a radio one its source.
    recording: Recording | None = None
    source: Source | None = None
    match kind:
        case Kind.track:
            track = session.get(Track, id)
            recording = track.recording if track is not None else None
        case Kind.recording:
            recording = session.get(Recording, id)
        case Kind.episode_song:
            episode = session.get(RadioEpisode, id)
            source = episode.source if episode is not None else None
        case Kind.episode_track:
            entry = session.get(RadioEpisodeTrack, id)
            source = entry.source if entry is not None else None
    playback: Playback | None = None
    if recording is not None:
        playback = playabilities(session, [recording], settings)[recording.id].playback
    elif source is not None:
        playback = try_resolve(source)
    if playback is None:
        raise not_found(f"a file to play for {song_id}")
    return playback


def _path(playback: Playback, settings: Settings) -> Path:
    # Checked on every stream: a symlink may have been swapped in.
    try:
        path = confined_path(playback.uri, settings)
    except NotInRepository, InvalidUri:
        raise not_found(f"file {playback.uri}") from None
    if not path.is_file():
        raise not_found(f"file {playback.uri}")
    return path


def stream(session: Session, settings: Settings, params: Params) -> Response:
    playback = song_playback(session, settings, params.require("id"))
    path = _path(playback, settings)
    offset_ms = params.integer("timeOffset", 0) * 1000
    if is_whole_file(playback) and not offset_ms:
        return FileResponse(path, media_type=playback.media_type)
    start = playback.start_ms + offset_ms
    if playback.end_ms is not None and start >= playback.end_ms:
        raise invalid("timeOffset is past the end of the song")
    fmt = transmux_format(playback.codec)
    args = ["-ss", f"{start / 1000:.3f}"]
    if playback.end_ms is not None:
        args += ["-to", f"{playback.end_ms / 1000:.3f}"]
    command = [
        "ffmpeg", "-nostdin", "-v", "error", *args, "-i", str(path),
        "-map", "0:a:0", "-c", "copy", "-map_metadata", "-1", "-f", fmt.muxer, "pipe:1",
    ]  # fmt: skip
    return StreamingResponse(_run(command), media_type=fmt.media_type)


async def _run(command: list[str]) -> AsyncIterator[bytes]:
    """ffmpeg's output as it comes; killed when the client goes away."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert process.stdout is not None
    try:
        while chunk := await process.stdout.read(CHUNK):
            yield chunk
        await process.wait()
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


def cover_art(session: Session, settings: Settings, params: Params) -> Response:
    """The image of an album, episode or show (the original: ``size`` is ignored)."""
    value = params.require("id")
    kind, id = parse_id(value, Kind.album, Kind.episode, Kind.show)
    uri: str | None = None
    match kind:
        case Kind.album:
            release_group = session.get(ReleaseGroup, id)
            uri = release_group.cover_uri if release_group else None
        case Kind.episode:
            episode = session.get(RadioEpisode, id)
            uri = episode.image_uri if episode else None
        case Kind.show:
            show = session.get(RadioShow, id)
            uri = show.image_uri if show else None
    path = covers.cover_file(uri, settings) if uri else None
    if path is None or not path.is_file():
        raise not_found(f"cover art {value}")
    media_type = mimetypes.guess_file_type(path)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "max-age=86400"})
