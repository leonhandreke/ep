"""Playlists: read and changed through ``ep.playlists``, as in the app.

An item is a song: a recording added from an album (``track_id``, while still a track
of it) is that track's song, another recording its own (``Kind.recording``), a radio
tracklist entry its slice (``Kind.episode_track``). Songs added are the same: a track
(with its album), a recording, a radio entry with a slice; a whole episode cannot be a
playlist item. ``comment`` and ``public`` are ignored (a playlist has neither).
"""

import uuid
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.orm import aliased, selectinload
from sqlmodel import Session, col, select

from ep.models import Playlist, PlaylistItem, RadioEpisodeTrack, Recording, Source, Track, rel
from ep.playlists import insert_item, remove_items
from ep.settings import Settings
from ep.subsonic.library import Key, load_songs
from ep.subsonic.protocol import Kind, Params, invalid, make_id, not_found, parse_id


def _summaries(session: Session, owner: str, id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """Playlists by name, with their song count and length (one statement)."""
    own, matched = aliased(Recording), aliased(Recording)
    entry, slice_ = aliased(RadioEpisodeTrack), aliased(Source)
    length = case(
        (
            col(PlaylistItem.episode_track_id).is_not(None),
            func.coalesce(
                col(slice_.end_ms) - func.coalesce(col(slice_.start_ms), 0),
                col(matched.length_ms),
            ),
        ),
        else_=col(own.length_ms),
    )
    stats = (
        select(
            col(PlaylistItem.playlist_id).label("playlist_id"),
            func.count().label("n"),
            func.sum(length).label("length_ms"),
        )
        .select_from(PlaylistItem)
        .outerjoin(own, col(own.id) == col(PlaylistItem.recording_id))
        .outerjoin(entry, col(entry.id) == col(PlaylistItem.episode_track_id))
        .outerjoin(slice_, col(slice_.id) == col(entry.source_id))
        .outerjoin(matched, col(matched.id) == col(entry.recording_id))
        .group_by(col(PlaylistItem.playlist_id))
        .subquery()
    )
    query = select(Playlist, stats.c.n, stats.c.length_ms).outerjoin(
        stats, stats.c.playlist_id == col(Playlist.id)
    )
    if id is not None:
        query = query.where(col(Playlist.id) == id)
    rows = session.exec(query.order_by(func.lower(col(Playlist.name)), col(Playlist.id)))
    return [
        {
            "id": make_id(Kind.playlist, playlist.id),
            "name": playlist.name,
            "owner": owner,
            "public": False,
            "songCount": n or 0,
            "duration": (length_ms or 0) // 1000,
            "created": playlist.created_at,
            "changed": playlist.updated_at,
        }
        for playlist, n, length_ms in rows
    ]


def _owner(params: Params) -> str:
    return params.get("u") or "ep"


def _load(session: Session, id: uuid.UUID) -> Playlist:
    playlist = session.exec(
        select(Playlist)
        .where(col(Playlist.id) == id)
        .options(selectinload(rel(Playlist.items)).joinedload(rel(PlaylistItem.track)))
        .execution_options(populate_existing=True)
    ).one_or_none()
    if playlist is None:
        raise not_found(f"playlist {make_id(Kind.playlist, id)}")
    return playlist


def _item_key(item: PlaylistItem) -> Key:
    if item.episode_track_id is not None:
        return (Kind.episode_track, item.episode_track_id)
    assert item.recording_id is not None
    track = item.track
    if track is not None and track.recording_id == item.recording_id:
        return (Kind.track, track.id)
    return (Kind.recording, item.recording_id)


def _detail(session: Session, settings: Settings, id: uuid.UUID, owner: str) -> dict[str, Any]:
    playlist = _load(session, id)
    [summary] = _summaries(session, owner, id)
    songs = load_songs(session, settings, [_item_key(item) for item in playlist.items])
    return {"playlist": summary | {"entry": songs}}


def get_playlists(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"playlists": {"playlist": _summaries(session, _owner(params))}}


def get_playlist(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    _, id = parse_id(params.require("id"), Kind.playlist)
    return _detail(session, settings, id, _owner(params))


def _item_fields(
    session: Session, song_id: str
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    """(recording_id, track_id, episode_track_id) of a playlist item playing the song."""
    kind, id = parse_id(song_id, Kind.track, Kind.recording, Kind.episode_track, Kind.episode_song)
    match kind:
        case Kind.track:
            track = session.get(Track, id)
            if track is None:
                raise not_found(f"song {song_id}")
            return track.recording_id, track.id, None
        case Kind.recording:
            if session.get(Recording, id) is None:
                raise not_found(f"song {song_id}")
            return id, None, None
        case Kind.episode_track:
            entry = session.get(RadioEpisodeTrack, id)
            if entry is None:
                raise not_found(f"song {song_id}")
            if entry.source_id is None:
                raise invalid(f"song {song_id} has no time range in its episode")
            return None, None, id
        case _:
            raise invalid("a whole radio episode cannot be in a playlist")


def _add(session: Session, playlist: Playlist, song_ids: list[str]) -> None:
    for song_id in song_ids:
        insert_item(session, playlist, None, *_item_fields(session, song_id))
        session.flush()
        session.refresh(playlist, ["items"])


def _remove(session: Session, playlist: Playlist, items: list[PlaylistItem]) -> None:
    remove_items(session, playlist, [item.id for item in items])
    session.flush()
    session.refresh(playlist, ["items"])


def create_playlist(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    """With ``name``: a new playlist of the songs (``songId``); with ``playlistId``: that
    playlist's songs replaced (and its name, with ``name``)."""
    song_ids = params.all("songId")
    if (existing := params.get("playlistId")) is not None:
        _, id = parse_id(existing, Kind.playlist)
        playlist = _load(session, id)
        if name := params.get("name"):
            playlist.name = name
        _remove(session, playlist, list(playlist.items))
    else:
        playlist = Playlist(name=params.require("name"))
        session.add(playlist)
        session.flush()
    _add(session, playlist, song_ids)
    session.commit()
    return _detail(session, settings, playlist.id, _owner(params))


def update_playlist(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    """``name``; ``songIndexToRemove`` (positions before the change), then
    ``songIdToAdd`` at the end."""
    _, id = parse_id(params.require("playlistId"), Kind.playlist)
    playlist = _load(session, id)
    if name := params.get("name"):
        playlist.name = name
    items = list(playlist.items)
    indexes = set(params.ints("songIndexToRemove"))
    if bad := [i for i in indexes if not 0 <= i < len(items)]:
        raise invalid(f"songIndexToRemove out of range: {bad[0]}")
    if indexes:
        _remove(session, playlist, [items[i] for i in indexes])
    _add(session, playlist, params.all("songIdToAdd"))
    session.commit()
    return {}


def delete_playlist(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    _, id = parse_id(params.require("id"), Kind.playlist)
    session.delete(_load(session, id))
    session.commit()
    return {}
