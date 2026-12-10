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

``POST /sources/{id}/move`` moves a managed file to where an import would put it now,
from the catalogue, and rewrites what names it (``ep.relocate``): ``dry_run=true`` only
says where; ``release_group_id`` picks the release group when the file's recording is
on several. A 409 (nothing changed) for a file that is not managed, not in the managed
repository, not there, not placed by the catalogue, or whose target exists already.
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse

from ep import covers
from ep.api.deps import SessionDep, SettingsDep, get_or_404
from ep.api.errors import CONFLICT, NOT_FOUND, ErrorRead, not_found
from ep.api.inputs import add_source, change_source
from ep.api.reads.sources import source_read
from ep.api.schemas import SourceCreate, SourceMoveRead, SourceRead, SourceUpdate
from ep.models import Source
from ep.playback import NotPlayable, resolve, try_resolve
from ep.relocate import CannotMove, UnknownReleaseGroup, move_file, plan_move
from ep.repositories import InvalidUri, NotInRepository, confined_path, local_path

router = APIRouter(prefix="/sources", tags=["sources"])

NOT_PLAYABLE: dict[int | str, dict[str, Any]] = {
    status.HTTP_409_CONFLICT: {"model": ErrorRead, "description": "Source has no file to play"}
}
OUTSIDE_REPOSITORY: dict[int | str, dict[str, Any]] = {
    status.HTTP_403_FORBIDDEN: {
        "model": ErrorRead,
        "description": "The file is outside its repository (through a symlink)",
    }
}


@router.post("", status_code=status.HTTP_201_CREATED, responses=CONFLICT)
def create_source(body: SourceCreate, session: SessionDep, settings: SettingsDep) -> SourceRead:
    """Create a source of any kind: a file (must exist), a slice of a source, a remote link.
    (``POST /recordings/{id}/sources`` adds one to a recording and answers with its
    sources.)

    A file is given by its ``ep://`` URI (``ep.repositories``) and must be inside its
    repository. Its codec,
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
    """Change a source. A file source's ``uri`` and a source's kind to or from ``file``
    cannot be changed (422): files come and go with imports. (``PATCH
    /recordings/{id}/sources/{id}`` does the same and answers with the recording's
    sources.)"""
    source = get_or_404(session, Source, id)
    change_source(session, source, body, settings)
    session.commit()
    return source_read(source, try_resolve(source), settings)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND | CONFLICT)
def delete_source(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> None:
    """Delete a source with no derived sources. Never deletes the file on disk (only the
    copy of the picture in it that EP stored, ``cover_uri``)."""
    source = get_or_404(session, Source, id)
    if source.children:
        raise HTTPException(status.HTTP_409_CONFLICT, "source still has derived sources")
    cover_uri = source.cover_uri
    session.delete(source)
    session.commit()
    if cover_uri:
        covers.remove_cover_file(cover_uri, settings)


@router.post("/{id}/move", responses=NOT_FOUND | CONFLICT)
def move_source(
    id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    dry_run: bool = False,
    release_group_id: uuid.UUID | None = None,
) -> SourceMoveRead:
    """Move a managed file to where an import would put it now, from what it plays in
    the catalogue (``Artist/Release Group/NN Title.ext``, ``Artist/Release Group/Release
    Group.ext`` for a single-file album, ``Artist/Title.ext`` for a recording on no
    release group), and point everything that names it there (``ep.relocate``).

    The file is copied, the references committed, then the old file and the directories
    it leaves empty are removed (``warnings`` if that fails: the source names the new
    file already). Already in place: nothing happens (``moved`` false). ``dry_run``: only
    where it would go. ``release_group_id``: the release group to place it on when its
    recording is on several (422 if it does not hold it). 409, nothing changed: not a
    ``managed`` file in the managed repository (watched repositories are read-only), no
    file there, nothing in the catalogue to place it by, several release groups and none
    named, or the target exists (on disk or as a source): it is never replaced."""
    source = get_or_404(session, Source, id, lock=True)
    try:
        move = plan_move(session, source, settings, release_group_id)
        if not dry_run:
            move_file(session, move)
    except CannotMove as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    except UnknownReleaseGroup as e:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", "release_group_id"),
                    "msg": str(e),
                    "input": str(release_group_id),
                }
            ]
        ) from None
    return SourceMoveRead(
        old_uri=move.old_uri,
        new_uri=move.new_uri,
        moved=move.moved,
        import_job_ids=move.import_job_ids,
        warnings=move.warnings,
        source=source_read(source, try_resolve(source), settings),
    )


@router.get(
    "/{id}/stream",
    response_class=FileResponse,
    responses=NOT_FOUND
    | NOT_PLAYABLE
    | OUTSIDE_REPOSITORY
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
    ``playback.end_ms`` (``GET /sources/{id}``). Remote-only sources are a 409, a file
    that is not there, or in a repository that is not configured, a 404, and one that
    leads out of its repository (a symlink) a 403.
    """
    source = get_or_404(session, Source, id)
    try:
        playback = resolve(source)
    except NotPlayable as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    try:
        local_path(playback.uri, settings)
    except NotInRepository as e:
        raise not_found(str(e)) from None
    except InvalidUri as e:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(e)) from None
    # Checked here, on every stream: a symlink may have been swapped in.
    try:
        path = confined_path(playback.uri, settings)
    except NotInRepository as e:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(e)) from None
    if not path.is_file():
        raise not_found(f"file not found: {playback.uri}")
    return FileResponse(path, media_type=playback.media_type)
