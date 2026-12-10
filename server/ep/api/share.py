"""Sharing: an album, a track or a playlist for anyone with its link, read only.

A share is addressed by its kind and the ID of what it shows: ``album`` (a release
group), ``track`` (a recording) or ``playlist``. There is no token: the ID is the
secret. ``EP_PUBLIC_URL`` (``ep.settings``) is where the server is reached from outside;
``GET /api/share-links/{kind}/{id}`` (authenticated, like the rest of the API) gives a
share's link, ``<public URL>/share/<kind>/<id>``, a 409 when it is not set.

The share page (``server/share``, a static Next.js build in ``EP_SHARE_DIR``) is served
at ``/share`` (``page_router``): its files by path, and its ``index.html`` for every
other path under it, so that it reads the kind and ID from the address. It reads the
public API under ``/api/share/`` (``router``), which ``ep.auth`` leaves open:

- ``GET /api/share/{kind}/{id}``: what it shows (``ShareRead``): title, artist, cover,
  and its tracks with what plays (only tracks with a file here play).
- ``.../tracks/{n}/audio``: a track's audio (``n`` counts from 0 over ``tracks``), as
  ``/sources/{id}/stream`` serves it: a whole file with HTTP Range, a time range of a
  file (a track of a single-file album, a radio entry) cut out by ffmpeg
  (``ep.cuts``); ``download=true`` sends it as an attachment.
- ``.../download``: a track's audio as an attachment; an album or playlist as a ZIP
  archive of its tracks that play (stored, not compressed: audio does not compress),
  streamed as it is written.
- ``.../cover`` and ``.../tracks/{n}/cover``: the share's image and a track's, served
  as ``/covers`` serves them (``ep.api.covers``).

Only what the share shows is served: no other entity can be reached from it. All of
it, and the page, carries ``X-Robots-Tag: noindex`` (``NoIndex``).
"""

import re
import subprocess
import time
import uuid
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Any
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ep import API_PREFIX
from ep.api import covers as cover_routes
from ep.api.deps import SessionDep, SettingsDep, found_or_404, get_or_404
from ep.api.entities import recording_albums
from ep.api.errors import NOT_FOUND, ErrorRead, not_found
from ep.api.playlists import playlist_detail
from ep.cuts import CHUNK, cut_command, cut_response, is_whole_file, transmux_format
from ep.models import Playlist, Recording, ReleaseGroup, Source, Track, rel
from ep.playback import NotPlayable, Playback, playabilities, resolve
from ep.repositories import InvalidUri, NotInRepository, confined_path
from ep.settings import Settings

router = APIRouter(prefix="/share", tags=["share"])
links_router = APIRouter(prefix="/share-links", tags=["share"])
page_router = APIRouter(include_in_schema=False)


class ShareKind(StrEnum):
    album = "album"
    track = "track"
    playlist = "playlist"


class ShareTrackRead(BaseModel):
    """A track of a share. The URLs are paths on this server; null where there is
    nothing (no file here to play, no image)."""

    # As the album numbers it ("3", "2-05" on a second disc); a playlist's position.
    number: str
    title: str
    artist: str
    # The album it is from (a track's or a playlist item's), if any.
    album: str | None
    length_ms: int | None
    cover_url: str | None
    stream_url: str | None
    download_url: str | None


class ShareRead(BaseModel):
    kind: ShareKind
    id: uuid.UUID
    title: str
    # The album's or track's artist; null for a playlist.
    artist: str | None
    # The album's release date (YYYY, YYYY-MM or YYYY-MM-DD); null if not known.
    date: str | None
    cover_url: str | None
    length_ms: int | None
    # The track's audio, or a ZIP archive of the tracks that play; null if none does.
    download_url: str | None
    tracks: list[ShareTrackRead]


class ShareLinkRead(BaseModel):
    url: str


@dataclass(frozen=True)
class _Cover:
    """An image as ``/covers`` serves it: its kind (``release-group``, ``recording``,
    ``radio-episode``, ``radio-show``), entity and version."""

    kind: str
    id: uuid.UUID
    version: str | None

    @classmethod
    def of(cls, url: str | None) -> _Cover | None:
        """From a ``cover_url`` the API gives (``/api/covers/<kind>/<id>[?v=]``)."""
        if url is None:
            return None
        parts = urlsplit(url)
        match = re.fullmatch(rf"{API_PREFIX}/covers/([a-z-]+)/([0-9a-f-]{{36}})", parts.path)
        if match is None:
            return None
        version = parse_qs(parts.query).get("v", [None])[0]
        return cls(match[1], uuid.UUID(match[2]), version)


@dataclass(frozen=True)
class _Entry:
    number: str
    title: str
    artist: str
    album: str | None
    length_ms: int | None
    cover: _Cover | None
    # The source that plays it, if one does here.
    source_id: uuid.UUID | None


@dataclass(frozen=True)
class _Share:
    kind: ShareKind
    id: uuid.UUID
    title: str
    artist: str | None
    date: str | None
    cover: _Cover | None
    entries: list[_Entry]


def _playing(session: Session, recordings: list[Recording], settings: Settings) -> dict:
    """The source each recording plays from here (None: it does not play)."""
    found = playabilities(session, recordings, settings)
    return {
        id: playability.playback.source_id if playability.playback is not None else None
        for id, playability in found.items()
    }


def _album(session: Session, settings: Settings, id: uuid.UUID) -> _Share:
    release_group = session.exec(
        select(ReleaseGroup)
        .where(ReleaseGroup.id == id)
        .options(
            selectinload(rel(ReleaseGroup.artist_credit)),
            selectinload(rel(ReleaseGroup.tracks))
            .selectinload(rel(Track.recording))
            .selectinload(rel(Recording.artist_credit)),
        )
    ).one_or_none()
    release_group = found_or_404(release_group, ReleaseGroup, id)
    tracks = sorted(release_group.tracks, key=lambda t: (t.disc, t.position))
    playing = _playing(session, [t.recording for t in tracks], settings)
    discs = len({t.disc for t in tracks}) > 1
    cover = (
        _Cover("release-group", id, cover_routes.covers.image_version(release_group.cover_uri))
        if release_group.cover_uri
        else None
    )
    entries = [
        _Entry(
            number=f"{t.disc}-{t.position:02}" if discs else str(t.position),
            title=t.title or t.recording.title,
            artist=t.recording.artist_credit.name,
            album=release_group.title,
            length_ms=t.recording.length_ms,
            cover=cover,
            source_id=playing[t.recording_id],
        )
        for t in tracks
    ]
    return _Share(
        ShareKind.album,
        id,
        release_group.title,
        release_group.artist_credit.name,
        release_group.date,
        cover,
        entries,
    )


def _track(session: Session, settings: Settings, id: uuid.UUID) -> _Share:
    recording = get_or_404(session, Recording, id)
    album = recording_albums(session, [id]).get(id)
    cover = _Cover.of(album.cover_url if album else None)
    entry = _Entry(
        number="1",
        title=recording.title,
        artist=recording.artist_credit.name,
        album=album.title if album else None,
        length_ms=recording.length_ms,
        cover=cover,
        source_id=_playing(session, [recording], settings)[id],
    )
    return _Share(ShareKind.track, id, recording.title, entry.artist, None, cover, [entry])


def _playlist(session: Session, settings: Settings, id: uuid.UUID) -> _Share:
    detail = playlist_detail(session, settings, id)
    albums = recording_albums(session, [i.recording.id for i in detail.items if i.recording])
    entries = []
    for item in detail.items:
        if item.recording is not None:
            cover = _Cover.of(item.recording.cover_url)
        elif item.episode_track is not None:
            episode = item.episode_track.episode
            cover = _Cover.of(episode.image_url or item.episode_track.show.image_url)
        else:
            cover = None
        if item.release_group is not None:
            album = item.release_group.title
        elif item.episode_track is not None:
            album = item.episode_track.episode.name
        elif item.recording is not None and item.recording.id in albums:
            album = albums[item.recording.id].title
        else:
            album = None
        entries.append(
            _Entry(
                number=str(item.position + 1),
                title=item.title,
                artist=item.artist,
                album=album,
                length_ms=item.length_ms,
                cover=cover,
                source_id=item.playback.source_id if item.playback is not None else None,
            )
        )
    return _Share(ShareKind.playlist, id, detail.name, None, None, None, entries)


_LOADERS = {ShareKind.album: _album, ShareKind.track: _track, ShareKind.playlist: _playlist}


def _load(session: Session, settings: Settings, kind: ShareKind, id: uuid.UUID) -> _Share:
    return _LOADERS[kind](session, settings, id)


def _cover_url(base: str, cover: _Cover | None) -> str | None:
    if cover is None:
        return None
    return f"{base}/cover?v={cover.version}" if cover.version else f"{base}/cover"


def _read(share: _Share) -> ShareRead:
    base = f"{API_PREFIX}/share/{share.kind}/{share.id}"
    tracks = []
    for n, entry in enumerate(share.entries):
        plays = entry.source_id is not None
        tracks.append(
            ShareTrackRead(
                number=entry.number,
                title=entry.title,
                artist=entry.artist,
                album=entry.album,
                length_ms=entry.length_ms,
                cover_url=_cover_url(f"{base}/tracks/{n}", entry.cover),
                stream_url=f"{base}/tracks/{n}/audio" if plays else None,
                download_url=f"{base}/tracks/{n}/audio?download=true" if plays else None,
            )
        )
    lengths = [e.length_ms for e in share.entries if e.length_ms is not None]
    return ShareRead(
        kind=share.kind,
        id=share.id,
        title=share.title,
        artist=share.artist,
        date=share.date,
        cover_url=_cover_url(base, share.cover),
        length_ms=sum(lengths) if lengths else None,
        download_url=(
            f"{base}/download" if any(e.source_id is not None for e in share.entries) else None
        ),
        tracks=tracks,
    )


FILE = NOT_FOUND | {
    status.HTTP_200_OK: {"content": {"audio/*": {}, "application/zip": {}}},
}


@router.get("/{kind}/{id}", responses=NOT_FOUND)
def get_share(
    kind: ShareKind, id: uuid.UUID, session: SessionDep, settings: SettingsDep
) -> ShareRead:
    """What a share shows: an album's tracks, a track, or a playlist's items."""
    return _read(_load(session, settings, kind, id))


def _entry(share: _Share, n: int) -> _Entry:
    if not 0 <= n < len(share.entries):
        raise not_found(f"{share.kind} {share.id} has no track {n}")
    return share.entries[n]


@dataclass(frozen=True)
class _Audio:
    playback: Playback
    path: Path

    @property
    def suffix(self) -> str:
        if is_whole_file(self.playback):
            return PurePosixPath(self.playback.uri).suffix.lstrip(".").lower()
        return transmux_format(self.playback.codec).suffix


def _audio(session: Session, settings: Settings, entry: _Entry) -> _Audio | None:
    """What the entry plays, if its file is here."""
    source = session.get(Source, entry.source_id) if entry.source_id else None
    if source is None:
        return None
    try:
        playback = resolve(source)
        # Checked on every request: a symlink may have been swapped in.
        path = confined_path(playback.uri, settings)
    except NotPlayable, NotInRepository, InvalidUri:
        return None
    return _Audio(playback, path) if path.is_file() else None


_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')


def _file_name(name: str) -> str:
    """A file name from a title: no path separators or characters systems refuse."""
    return _UNSAFE.sub("_", name).strip(" .") or "untitled"


def _attachment(name: str) -> str:
    """A ``Content-Disposition`` for a download named ``name`` (any script: RFC 6266)."""
    ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def _entry_name(share: _Share, entry: _Entry, suffix: str) -> str:
    if share.kind is ShareKind.album and entry.artist == share.artist:
        name = f"{entry.number.zfill(2)} {entry.title}"
    elif share.kind is ShareKind.track:
        name = f"{entry.artist} - {entry.title}"
    else:
        name = f"{entry.number.zfill(2)} {entry.artist} - {entry.title}"
    return f"{_file_name(name)}.{suffix}"


def _share_name(share: _Share) -> str:
    return _file_name(f"{share.artist} - {share.title}" if share.artist else share.title)


def _track_audio(share: _Share, entry: _Entry, audio: _Audio, download: bool) -> Response:
    headers = (
        {"Content-Disposition": _attachment(_entry_name(share, entry, audio.suffix))}
        if download
        else None
    )
    if is_whole_file(audio.playback):
        return FileResponse(audio.path, media_type=audio.playback.media_type, headers=headers)
    return cut_response(audio.path, audio.playback, audio.playback.start_ms, headers)


@router.get(
    "/{kind}/{id}/tracks/{n}/audio",
    response_class=FileResponse,
    responses=FILE
    | {status.HTTP_206_PARTIAL_CONTENT: {"description": "The requested byte range (Range)"}},
)
def get_share_track_audio(
    kind: ShareKind,
    id: uuid.UUID,
    n: int,
    session: SessionDep,
    settings: SettingsDep,
    download: Annotated[bool, Query(description="Send it as an attachment.")] = False,
) -> Response:
    """A track's audio: a whole file with HTTP Range, a cut of a file streamed."""
    share = _load(session, settings, kind, id)
    entry = _entry(share, n)
    audio = _audio(session, settings, entry)
    if audio is None:
        raise not_found(f"track {n} of {kind} {id} does not play here")
    return _track_audio(share, entry, audio, download)


class _Sink:
    """Where ``zipfile`` writes: not seekable, so it writes data descriptors and the
    archive can be sent as it is made."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def take(self) -> Iterator[bytes]:
        chunks, self.chunks = self.chunks, []
        yield from chunks


def _zip(folder: str, files: list[tuple[str, _Audio]]) -> Iterator[bytes]:
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as archive:
        for name, audio in files:
            modified = time.localtime(audio.path.stat().st_mtime)
            info = zipfile.ZipInfo(f"{folder}/{name}", date_time=modified[:6])
            info.compress_type = zipfile.ZIP_STORED
            with archive.open(info, "w", force_zip64=True) as entry:
                if is_whole_file(audio.playback):
                    with audio.path.open("rb") as source:
                        while chunk := source.read(CHUNK):
                            entry.write(chunk)
                            yield from sink.take()
                else:
                    yield from _write_cut(audio, entry, sink)
            yield from sink.take()
    yield from sink.take()


def _write_cut(audio: _Audio, entry: Any, sink: _Sink) -> Iterator[bytes]:
    command = cut_command(audio.path, audio.playback, audio.playback.start_ms)
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:
        assert process.stdout is not None
        try:
            while chunk := process.stdout.read(CHUNK):
                entry.write(chunk)
                yield from sink.take()
        finally:
            if process.poll() is None:
                process.kill()


@router.get("/{kind}/{id}/download", response_class=FileResponse, responses=FILE)
def download_share(
    kind: ShareKind, id: uuid.UUID, session: SessionDep, settings: SettingsDep
) -> Response:
    """A track's audio, or an album's or playlist's tracks that play as a ZIP archive
    (a folder named after it, a file per track: number, artist, title), as attachments."""
    share = _load(session, settings, kind, id)
    playing = [
        (entry, audio)
        for entry in share.entries
        if (audio := _audio(session, settings, entry)) is not None
    ]
    if not playing:
        raise not_found(f"nothing of {kind} {id} plays here")
    if kind is ShareKind.track:
        [(entry, audio)] = playing
        return _track_audio(share, entry, audio, download=True)
    folder = _share_name(share)
    files = [(_entry_name(share, entry, audio.suffix), audio) for entry, audio in playing]
    return StreamingResponse(
        _zip(folder, files),
        media_type="application/zip",
        headers={"Content-Disposition": _attachment(f"{folder}.zip")},
    )


_COVER_ROUTES = {
    "release-group": cover_routes.get_release_group_cover,
    "recording": cover_routes.get_recording_cover,
    "radio-episode": cover_routes.get_radio_episode_image,
    "radio-show": cover_routes.get_radio_show_image,
}


def _cover(
    cover: _Cover | None, v: str | None, request: Request, session: Session, settings: Settings
) -> Response:
    if cover is None:
        raise not_found("no image")
    return _COVER_ROUTES[cover.kind](cover.id, request, session, settings, v)


@router.get("/{kind}/{id}/cover", response_class=FileResponse, responses=cover_routes.IMAGE)
def get_share_cover(
    kind: ShareKind,
    id: uuid.UUID,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    v: cover_routes.Version = None,
) -> Response:
    """The share's image (an album's cover, a track's); none for a playlist."""
    return _cover(_load(session, settings, kind, id).cover, v, request, session, settings)


@router.get(
    "/{kind}/{id}/tracks/{n}/cover", response_class=FileResponse, responses=cover_routes.IMAGE
)
def get_share_track_cover(
    kind: ShareKind,
    id: uuid.UUID,
    n: int,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    v: cover_routes.Version = None,
) -> Response:
    """A track's image: its album's cover, its file's picture, its radio episode's."""
    share = _load(session, settings, kind, id)
    return _cover(_entry(share, n).cover, v, request, session, settings)


NO_PUBLIC_URL: dict[int | str, dict[str, Any]] = {
    status.HTTP_409_CONFLICT: {"model": ErrorRead, "description": "EP_PUBLIC_URL is not set"}
}

_MODELS = {ShareKind.album: ReleaseGroup, ShareKind.track: Recording, ShareKind.playlist: Playlist}


@links_router.get("/{kind}/{id}", responses=NOT_FOUND | NO_PUBLIC_URL)
def get_share_link(
    kind: ShareKind, id: uuid.UUID, session: SessionDep, settings: SettingsDep
) -> ShareLinkRead:
    """The public link to an album (release group), a track (recording) or a playlist:
    a page anyone with it can open, play and download from (``ep.api.share``)."""
    get_or_404(session, _MODELS[kind], id)
    if settings.public_url is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "sharing is off: EP_PUBLIC_URL is not set")
    return ShareLinkRead(url=f"{settings.public_url}/share/{kind}/{id}")


# The page.


def _page_file(settings: Settings, path: str) -> Path | None:
    """The share page's file at ``path``; its ``index.html`` for any other path."""
    root = settings.share_dir.resolve()
    if path:
        candidate = (root / path).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
        # Next.js writes a page as <name>.html.
        html = candidate.with_name(candidate.name + ".html")
        if html.is_relative_to(root) and html.is_file():
            return html
    index = root / "index.html"
    return index if index.is_file() else None


@page_router.get("/share")
@page_router.get("/share/{path:path}")
def share_page(settings: SettingsDep, path: str = "") -> Response:
    file = _page_file(settings, path)
    if file is None:
        raise not_found("the share page is not built (server/share: npm run build)")
    # Next.js names its assets by content (_next/static): cached for good.
    immutable = path.startswith("_next/static/")
    headers = {"Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache"}
    return FileResponse(file, headers=headers)


class NoIndex:
    """``X-Robots-Tag: noindex, nofollow`` on the share page and its API: shared links
    are not for search engines."""

    PREFIXES = ("/share/", f"{API_PREFIX}/share/")

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path: str = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/share" or path.startswith(self.PREFIXES)):
            return await self.app(scope, receive, send)

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [*message.get("headers", []), (b"x-robots-tag", b"noindex, nofollow")]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_header)
