"""Playlists: read and changed through ``ep.playlists``, as in the app.

An item is shown as a song players have synced (``ep.subsonic.library``), since they
drop items they do not know: a recording added from an album (``track_id``, while still
a track of it) is that track's song; another recording, and the recording a radio entry
is matched to, are the song of its oldest track (else the recording's own,
``Kind.recording``, when it is on no album). So a radio entry plays the way its
recording plays (an excerpt, or a library file if there is one), not necessarily its own
slice. An unmatched radio entry is its slice (``Kind.episode_track``).

Songs added are the same: a track (with its album), a recording, a radio entry with a
slice; a whole episode cannot be a playlist item. ``createPlaylist`` with a playlist id
(how clients save an edited playlist: all its songs again) keeps the items whose song
is in the list, so a radio entry stays one; only songs new to it become items, as
recordings. ``comment`` and ``public`` are ignored (a playlist has neither).
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.orm import aliased, selectinload
from sqlmodel import Session, col, select

from ep.models import (
    Playlist,
    PlaylistItem,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Source,
    Track,
    rel,
)
from ep.playlists import insert_item, remove_items, renumber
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


def _song_keys(session: Session, items: Sequence[PlaylistItem]) -> list[Key]:
    """The song of each item (see the module docstring); one statement for the tracks."""
    entries = [item.episode_track_id for item in items if item.episode_track_id is not None]
    matched = dict(
        session.exec(
            select(RadioEpisodeTrack.id, RadioEpisodeTrack.recording_id).where(
                col(RadioEpisodeTrack.id).in_(entries)
            )
        ).all()
        if entries
        else []
    )

    def recording_of(item: PlaylistItem) -> uuid.UUID | None:
        if item.episode_track_id is not None:
            return matched.get(item.episode_track_id)
        track = item.track
        return (
            None
            if track is not None and track.recording_id == item.recording_id
            else item.recording_id
        )

    needed = {id for item in items if (id := recording_of(item)) is not None}
    first_track: dict[uuid.UUID, uuid.UUID] = {}
    if needed:
        for recording_id, track_id in session.exec(
            select(Track.recording_id, Track.id)
            .join(ReleaseGroup, col(ReleaseGroup.id) == col(Track.release_group_id))
            .where(col(Track.recording_id).in_(needed))
            .order_by(col(ReleaseGroup.date).asc().nulls_last(), col(Track.id))
        ):
            first_track.setdefault(recording_id, track_id)
    keys: list[Key] = []
    for item in items:
        if (recording_id := recording_of(item)) is not None:
            track_id = first_track.get(recording_id)
            keys.append((Kind.track, track_id) if track_id else (Kind.recording, recording_id))
        elif item.episode_track_id is not None:
            keys.append((Kind.episode_track, item.episode_track_id))
        else:
            assert item.track_id is not None
            keys.append((Kind.track, item.track_id))
    return keys


def _detail(session: Session, settings: Settings, id: uuid.UUID, owner: str) -> dict[str, Any]:
    playlist = _load(session, id)
    [summary] = _summaries(session, owner, id)
    songs = load_songs(session, settings, _song_keys(session, playlist.items))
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


def _replace(session: Session, playlist: Playlist, song_ids: list[str]) -> None:
    """The playlist's songs become ``song_ids``: an item whose song is in the list stays
    (each once, in list order), the others go, songs left over become new items."""
    current = list(playlist.items)
    free: dict[Key, list[PlaylistItem]] = defaultdict(list)
    for item, key in zip(current, _song_keys(session, current), strict=True):
        free[key].append(item)
    ordered: list[PlaylistItem] = []
    for song_id in song_ids:
        key = parse_id(song_id)
        if free[key]:
            ordered.append(free[key].pop(0))
            continue
        recording_id, track_id, episode_track_id = _item_fields(session, song_id)
        item = PlaylistItem(
            playlist_id=playlist.id,
            # Renumbered below; unique only at commit (deferred).
            position=len(current) + len(ordered),
            recording_id=recording_id,
            track_id=track_id,
            episode_track_id=episode_track_id,
        )
        session.add(item)
        ordered.append(item)
    for unused in (item for items in free.values() for item in items):
        session.delete(unused)
    renumber(playlist, ordered)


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
        _replace(session, playlist, song_ids)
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
