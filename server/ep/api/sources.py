"""Sources: file facts, streaming and audio formats.

``/sources/{id}/stream`` is a ``FileResponse``: ``Content-Type`` is the file's container
as probed at import (``source.media_type``: ``audio/mpeg``, ``audio/mp4``, ``audio/flac``,
``audio/ogg``, ``audio/webm``, ...; the extension for a file not probed), the same as
``PlaybackRead.media_type``, which comes with ``codec`` (ffprobe's name: ``mp3``, ``aac``,
``flac``, ``opus``, ``vorbis``, ...: a container does not say its codec),
``Content-Length``, ``Accept-Ranges: bytes``, and ``206`` with ``Content-Range`` for
ranges, including AVPlayer's first ``bytes=0-1`` probe (``tests/test_api_sources.py``);
AVPlayer sends no ``HEAD``. AVFoundation plays MP3, AAC/ALAC in MP4/M4A, FLAC, WAV and
AIFF. It does not play Ogg (Opus or Vorbis) or WebM: that is what yt-dlp keeps from
YouTube (``-x`` keeps the original codec), and SoundCloud/NTS downloads may be Opus too.
EP does not transcode.
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse

from ep.api.deps import SessionDep, SettingsDep, get_or_404
from ep.api.errors import CONFLICT, NOT_FOUND, ErrorRead, not_found
from ep.api.inputs import add_source, change_source
from ep.api.reads.sources import source_read
from ep.api.schemas import SourceCreate, SourceRead, SourceUpdate
from ep.media_roots import is_within_media_roots
from ep.models import Source
from ep.playback import NotPlayable, resolve, try_resolve

router = APIRouter(prefix="/sources", tags=["sources"])

NOT_PLAYABLE: dict[int | str, dict[str, Any]] = {
    status.HTTP_409_CONFLICT: {"model": ErrorRead, "description": "Source has no file to play"}
}
OUTSIDE_MEDIA_ROOTS: dict[int | str, dict[str, Any]] = {
    status.HTTP_403_FORBIDDEN: {
        "model": ErrorRead,
        "description": "The file is outside the configured media roots",
    }
}


@router.post("", status_code=status.HTTP_201_CREATED, responses=CONFLICT)
def create_source(body: SourceCreate, session: SessionDep, settings: SettingsDep) -> SourceRead:
    """Create a source of any kind: a file (must exist), a slice of a source, a remote link.
    (``POST /recordings/{id}/sources`` adds one to a recording and answers with its
    sources.)

    A file must lie under one of the media roots (``EP_MEDIA_ROOTS``); a host path in a
    directory of ``EP_HOST_PATHS`` is taken as the server path it maps to. Its codec,
    duration, size and stream facts are read from the file.
    """
    source = add_source(session, body, settings)
    session.commit()
    return source_read(source, try_resolve(source), settings)


@router.get("/{id}", responses=NOT_FOUND)
def get_source(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> SourceRead:
    source = get_or_404(session, Source, id)
    return source_read(source, try_resolve(source), settings)


@router.patch("/{id}", responses=NOT_FOUND | CONFLICT)
def update_source(
    id: uuid.UUID, body: SourceUpdate, session: SessionDep, settings: SettingsDep
) -> SourceRead:
    """Change a source; a file's new ``uri`` (to locate a moved file) may be a host path
    (``EP_HOST_PATHS``). A file found at its new ``uri`` is read again (media type,
    codec, ...: it may have been re-encoded). (``PATCH /recordings/{id}/sources/{id}``
    does the same and answers with the recording's sources.)"""
    source = get_or_404(session, Source, id)
    change_source(session, source, body, settings)
    session.commit()
    return source_read(source, try_resolve(source), settings)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND | CONFLICT)
def delete_source(id: uuid.UUID, session: SessionDep) -> None:
    """Delete a source with no derived sources. Never deletes the file on disk."""
    source = get_or_404(session, Source, id)
    if source.children:
        raise HTTPException(status.HTTP_409_CONFLICT, "source still has derived sources")
    session.delete(source)
    session.commit()


@router.get(
    "/{id}/stream",
    response_class=FileResponse,
    responses=NOT_FOUND
    | NOT_PLAYABLE
    | OUTSIDE_MEDIA_ROOTS
    | {
        status.HTTP_200_OK: {"content": {"audio/*": {}}, "description": "The whole audio file"},
        status.HTTP_206_PARTIAL_CONTENT: {
            "content": {"audio/*": {}},
            "description": "The requested byte range (Range header)",
        },
    },
)
def stream_source(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> FileResponse:
    """The audio file a source resolves to, with HTTP Range support.

    For a slice this is the whole underlying file: play from ``playback.start_ms`` to
    ``playback.end_ms`` (``GET /sources/{id}``). Remote-only sources are a 409, files
    outside the media roots (``EP_MEDIA_ROOTS``) a 403.
    """
    source = get_or_404(session, Source, id)
    try:
        playback = resolve(source)
    except NotPlayable as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    # Checked again here: the roots may have changed, or a symlink been swapped in.
    if not is_within_media_roots(playback.path, settings.media_roots):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "file is outside the media roots")
    if not playback.path.is_file():
        raise not_found(f"file not found: {playback.path}")
    return FileResponse(playback.path, media_type=playback.media_type)
