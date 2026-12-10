"""Playlists: a name and an ordered list of items, each a library recording or a radio
episode track (``ep.models.playlist``).

Item writes answer with the whole playlist (``PlaylistDetail``), renumber the positions
(0, 1, ...: a cascade may have left gaps) and bump the playlist's ``updated_at``
(``ep.playlists``).

``GET /playlists`` (not paged) is ordered by name ignoring case; ``recording_id`` or
``episode_track_id`` filter to the playlists containing it, with ``matching_item_ids``.
``POST /playlists/{id}/items`` takes ``recording_id`` and/or ``track_id``, or
``episode_track_id``, and ``position`` (insert before; default and past the end append);
an episode track without a slice (no time in its episode) is added all the same, and
does not play. ``DELETE
/playlists/{id}/items?item_id=...`` (repeated, at least one) removes them all or, if any
is not an item of the playlist, none (404). ``POST /playlists/{id}/items/musicbrainz``
adds a track from MusicBrainz (``recording_mbid`` on ``release_mbid``, e.g. a hit of
``GET /musicbrainz/tracks``): the whole release is added to the library as metadata
first (``ep.importers.musicbrainz.add_release``), unless the library has it already. ``PUT
/playlists/{id}/items/order`` takes every item id once, else 422. A radio item plays
the episode track's slice only (``playback``), a recording item the way the recording
plays (``recording.playability``); ``length_ms`` is the recording's, for a radio item
the slice's (else the matched recording's). ``GET /playlists/{id}`` is six statements,
``GET /playlists`` one. A playlist's name is non-empty, not unique.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import ColumnElement, case, null, or_
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import aliased, selectinload
from sqlmodel import Session, col, func, select

from ep.api.deps import (
    MusicBrainzDep,
    SessionDep,
    SettingsDep,
    found_or_404,
    get_or_404,
    get_or_422,
)
from ep.api.entities import recording_albums
from ep.api.errors import BAD_GATEWAY, CONFLICT, NOT_FOUND, not_found, unprocessable
from ep.api.reads.playback import playability_read, playback_read
from ep.api.reads.radio import (
    EpisodeTrackPlaybacks,
    episode_track_sources,
)
from ep.api.schemas import (
    PlayableRecordingRead,
    PlaylistCreate,
    PlaylistDetail,
    PlaylistItemCreate,
    PlaylistItemKind,
    PlaylistItemRead,
    PlaylistMusicBrainzItemCreate,
    PlaylistOrderWrite,
    PlaylistRadioEpisodeTrackRead,
    PlaylistRead,
    PlaylistUpdate,
    RadioEpisodeRead,
    RadioShowRead,
    ReleaseGroupRead,
)
from ep.importers.mb_releases import has_recording
from ep.importers.musicbrainz import ReleaseConflict, add_release
from ep.metadata.musicbrainz import MusicBrainzError, MusicBrainzNotFound
from ep.models import (
    ArtistCredit,
    Playlist,
    PlaylistItem,
    RadioEpisode,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Source,
    Track,
    rel,
)
from ep.playback import playabilities_of, resolve_where_flagged
from ep.playlists import insert_item, remove_items, renumber
from ep.settings import Settings

router = APIRouter(prefix="/playlists", tags=["playlists"])


# Reading


def _summaries(
    session: Session, where: ColumnElement[bool] | None, match: ColumnElement[bool] | None
) -> list[PlaylistRead]:
    """Playlists (``where``) with their item count and length, by name; with ``match``
    (a condition on ``PlaylistItem``) only those with a matching item, and their ids.
    One statement. The length of an item is as ``_item_length``."""
    own, matched = aliased(Recording), aliased(Recording)
    episode_track, slice_ = aliased(RadioEpisodeTrack), aliased(Source)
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
    matching = (
        func.array_agg(aggregate_order_by(col(PlaylistItem.id), col(PlaylistItem.position)))
        .filter(match)
        .label("matching")
        if match is not None
        else None
    )
    stats = (
        select(
            col(PlaylistItem.playlist_id).label("playlist_id"),
            func.count().label("item_count"),
            func.sum(length).label("length_ms"),
            *([matching] if matching is not None else []),
        )
        .select_from(PlaylistItem)
        .outerjoin(own, col(own.id) == col(PlaylistItem.recording_id))
        .outerjoin(episode_track, col(episode_track.id) == col(PlaylistItem.episode_track_id))
        .outerjoin(slice_, col(slice_.id) == col(episode_track.source_id))
        .outerjoin(matched, col(matched.id) == col(episode_track.recording_id))
        .group_by(col(PlaylistItem.playlist_id))
        .subquery()
    )
    query = select(
        Playlist,
        stats.c.item_count,
        stats.c.length_ms,
        stats.c.matching if matching is not None else null(),
    ).outerjoin(stats, stats.c.playlist_id == col(Playlist.id))
    if where is not None:
        query = query.where(where)
    if matching is not None:
        query = query.where(stats.c.matching.is_not(None))
    rows = session.exec(query.order_by(func.lower(col(Playlist.name)), col(Playlist.id))).all()
    return [
        PlaylistRead(
            id=playlist.id,
            created_at=playlist.created_at,
            updated_at=playlist.updated_at,
            name=playlist.name,
            item_count=item_count or 0,
            length_ms=length_ms or 0,
            matching_item_ids=list(matching_ids or []),
        )
        for playlist, item_count, length_ms, matching_ids in rows
    ]


def _summary(session: Session, id: uuid.UUID) -> PlaylistRead:
    [summary] = _summaries(session, col(Playlist.id) == id, None)
    return summary


def _load(session: Session, id: uuid.UUID) -> Playlist:
    """The playlist with its items and everything they show (a fixed number of
    statements)."""
    items = selectinload(rel(Playlist.items))
    episode_track = items.joinedload(rel(PlaylistItem.episode_track))
    playlist = (
        session.exec(
            select(Playlist)
            .where(Playlist.id == id)
            .options(
                items.joinedload(rel(PlaylistItem.recording))
                .joinedload(rel(Recording.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
                items.joinedload(rel(PlaylistItem.track))
                .joinedload(rel(Track.release_group))
                .joinedload(rel(ReleaseGroup.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
                episode_track.joinedload(rel(RadioEpisodeTrack.source)),
                episode_track.joinedload(rel(RadioEpisodeTrack.episode)).joinedload(
                    rel(RadioEpisode.show)
                ),
                episode_track.joinedload(rel(RadioEpisodeTrack.recording))
                .joinedload(rel(Recording.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
            )
            .execution_options(populate_existing=True)
        )
        .unique()
        .one_or_none()
    )
    return found_or_404(playlist, Playlist, id)


def _item_length(item: PlaylistItem) -> int | None:
    """A recording's length; for an episode track its slice's, else its recording's."""
    if (episode_track := item.episode_track) is not None:
        source = episode_track.source
        if source is not None and source.end_ms is not None:
            return source.end_ms - (source.start_ms or 0)
        return episode_track.recording.length_ms if episode_track.recording is not None else None
    return item.recording.length_ms if item.recording is not None else None


def playlist_detail(session: Session, settings: Settings, id: uuid.UUID) -> PlaylistDetail:
    """The playlist with its items as ``GET /playlists/{id}`` gives it (also the
    share page's, ``ep.api.share``)."""
    playlist = _load(session, id)
    items = playlist.items
    episode_tracks = [item.episode_track for item in items if item.episode_track is not None]
    recordings = {item.recording.id: item.recording for item in items if item.recording}
    recordings |= {
        episode_track.recording.id: episode_track.recording
        for episode_track in episode_tracks
        if episode_track.recording
    }
    # Everything that plays, in one statement: the recordings' sources and the slices.
    where = episode_track_sources(episode_tracks, recording_ids=recordings)
    resolved = resolve_where_flagged(session, where) if where is not None else []
    found = playabilities_of(recordings.values(), resolved, settings)
    albums = recording_albums(session, recordings)
    track_playbacks = EpisodeTrackPlaybacks(resolved, albums)

    def recording_read(recording: Recording) -> PlayableRecordingRead:
        return PlayableRecordingRead.from_row(
            recording,
            playability=playability_read(found[recording.id]),
            cover_url=albums[recording.id].cover_url if recording.id in albums else None,
        )

    reads = []
    for position, item in enumerate(items):
        if (episode_track := item.episode_track) is not None:
            recording = episode_track.recording
            playback = (
                track_playbacks.by_source.get(episode_track.source_id)
                if episode_track.source_id
                else None
            )
            reads.append(
                PlaylistItemRead(
                    id=item.id,
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                    position=position,
                    kind=PlaylistItemKind.episode_track,
                    recording=recording_read(recording) if recording is not None else None,
                    track_id=None,
                    release_group=None,
                    episode_track=PlaylistRadioEpisodeTrackRead(
                        track=track_playbacks.track(episode_track),
                        episode=RadioEpisodeRead.model_validate(episode_track.episode),
                        show=RadioShowRead.model_validate(episode_track.episode.show),
                    ),
                    title=recording.title if recording is not None else episode_track.title_text,
                    artist=(
                        recording.artist_credit.name
                        if recording is not None
                        else episode_track.artist_text
                    ),
                    length_ms=_item_length(item),
                    playback=playback_read(playback),
                )
            )
            continue
        recording = item.recording
        assert recording is not None
        # The album it was added from, while the track is still one of this recording.
        track = item.track if item.track and item.track.recording_id == recording.id else None
        playability = found[recording.id]
        reads.append(
            PlaylistItemRead(
                id=item.id,
                created_at=item.created_at,
                updated_at=item.updated_at,
                position=position,
                kind=PlaylistItemKind.recording,
                recording=recording_read(recording),
                track_id=track.id if track is not None else None,
                release_group=(
                    ReleaseGroupRead.model_validate(track.release_group) if track else None
                ),
                episode_track=None,
                title=(track.title if track and track.title else None) or recording.title,
                artist=recording.artist_credit.name,
                length_ms=_item_length(item),
                playback=playback_read(playability.playback),
            )
        )
    return PlaylistDetail(
        id=playlist.id,
        created_at=playlist.created_at,
        updated_at=playlist.updated_at,
        name=playlist.name,
        item_count=len(reads),
        length_ms=sum(read.length_ms or 0 for read in reads),
        items=reads,
    )


@router.get("")
def list_playlists(
    session: SessionDep,
    recording_id: uuid.UUID | None = None,
    episode_track_id: uuid.UUID | None = None,
) -> list[PlaylistRead]:
    """All playlists, by name (not paged). With ``recording_id`` and/or
    ``episode_track_id``, only those that contain the recording (as a recording item,
    not as a radio episode track matched to it) or the radio episode track, each with
    the ids of the items that are it (``matching_item_ids``)."""
    conditions: list[ColumnElement[bool]] = []
    if recording_id is not None:
        conditions.append(col(PlaylistItem.recording_id) == recording_id)
    if episode_track_id is not None:
        conditions.append(col(PlaylistItem.episode_track_id) == episode_track_id)
    return _summaries(session, None, or_(*conditions) if conditions else None)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_playlist(body: PlaylistCreate, session: SessionDep) -> PlaylistRead:
    playlist = Playlist(name=body.name)
    session.add(playlist)
    session.commit()
    return _summary(session, playlist.id)


@router.get("/{id}", responses=NOT_FOUND)
def get_playlist(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> PlaylistDetail:
    """A playlist with its items in order, each with what it shows and how it plays."""
    return playlist_detail(session, settings, id)


@router.patch("/{id}", responses=NOT_FOUND)
def update_playlist(id: uuid.UUID, body: PlaylistUpdate, session: SessionDep) -> PlaylistRead:
    playlist = get_or_404(session, Playlist, id)
    playlist.sqlmodel_update(body.model_dump())
    session.commit()
    return _summary(session, id)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_playlist(id: uuid.UUID, session: SessionDep) -> None:
    """Delete a playlist and its items (not what they point at)."""
    session.delete(get_or_404(session, Playlist, id))
    session.commit()


# Items


@router.post("/{id}/items", status_code=status.HTTP_201_CREATED, responses=NOT_FOUND | CONFLICT)
def add_playlist_item(
    id: uuid.UUID, body: PlaylistItemCreate, session: SessionDep, settings: SettingsDep
) -> PlaylistDetail:
    """Add a recording (from an album: with its ``track_id``) or a radio episode track,
    before the item at ``position`` (default: at the end). The same thing may be in a
    playlist more than once. An episode track without a time range (no slice) is added
    too and does not play (``playback`` null), as a library item without a source. 422
    for an unknown recording, track or episode track, or a track of another recording."""
    playlist = get_or_404(session, Playlist, id)
    recording_id = body.recording_id
    if recording_id is not None:
        get_or_422(session, Recording, recording_id, ("recording_id",))
    if body.track_id is not None:
        track = get_or_422(session, Track, body.track_id, ("track_id",))
        if recording_id is None:
            recording_id = track.recording_id
        elif track.recording_id != recording_id:
            raise unprocessable(
                ("track_id",), "not a track of the recording", str(body.track_id), "value_error"
            )
    if body.episode_track_id is not None:
        get_or_422(session, RadioEpisodeTrack, body.episode_track_id, ("episode_track_id",))
    insert_item(
        session, playlist, body.position, recording_id, body.track_id, body.episode_track_id
    )
    session.commit()
    return playlist_detail(session, settings, id)


def _release_track(
    session: Session, release_mbid: uuid.UUID, recording_mbid: uuid.UUID
) -> Track | None:
    """The first track of the recording on the release group added from the release."""
    return session.exec(
        select(Track)
        .join(ReleaseGroup, col(ReleaseGroup.id) == col(Track.release_group_id))
        .join(Recording, col(Recording.id) == col(Track.recording_id))
        .where(ReleaseGroup.release_mbid == release_mbid, Recording.mbid == recording_mbid)
        .order_by(col(Track.disc), col(Track.position))
        .limit(1)
    ).first()


def _library_recording(
    session: Session, recording_mbid: uuid.UUID
) -> tuple[Recording, Track | None] | None:
    """The library recording with the MBID and its first track (by album date), if any."""
    recording = session.exec(select(Recording).where(Recording.mbid == recording_mbid)).first()
    if recording is None:
        return None
    track = session.exec(
        select(Track)
        .join(ReleaseGroup, col(ReleaseGroup.id) == col(Track.release_group_id))
        .where(Track.recording_id == recording.id)
        .order_by(
            col(ReleaseGroup.date).is_(None),
            col(ReleaseGroup.date),
            col(Track.disc),
            col(Track.position),
        )
        .limit(1)
    ).first()
    return recording, track


@router.post(
    "/{id}/items/musicbrainz",
    status_code=status.HTTP_201_CREATED,
    responses=NOT_FOUND | CONFLICT | BAD_GATEWAY,
)
def add_playlist_item_from_musicbrainz(
    id: uuid.UUID,
    body: PlaylistMusicBrainzItemCreate,
    session: SessionDep,
    settings: SettingsDep,
    musicbrainz: MusicBrainzDep,
) -> PlaylistDetail:
    """Add a track from MusicBrainz: the recording ``recording_mbid`` on the release
    ``release_mbid``, before the item at ``position`` (default: at the end).

    The whole release is added to the library as metadata (no files), as ``POST
    /musicbrainz/import`` adds it (with its cover), unless the library has a release
    group from it with a track of the recording already; the item is that track.
    Should the library have the release group from another release, the item is the
    library recording with the MBID (on an album of it, if any), else 409. 422 if
    MusicBrainz has no such release or the recording is not on it; 502 if MusicBrainz
    fails."""
    playlist = get_or_404(session, Playlist, id)
    track = _release_track(session, body.release_mbid, body.recording_mbid)
    recording_id = track.recording_id if track is not None else None
    if track is None:
        try:
            release = musicbrainz.get_release(body.release_mbid)
        except MusicBrainzNotFound as e:
            raise unprocessable(
                ("release_mbid",), "not a MusicBrainz release", str(body.release_mbid)
            ) from e
        except MusicBrainzError as e:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
        if not has_recording(release, body.recording_mbid):
            raise unprocessable(
                ("recording_mbid",),
                "not a recording of the release",
                str(body.recording_mbid),
                "value_error",
            )
        try:
            add_release(session, release, musicbrainz, settings)
        except ReleaseConflict as e:
            session.rollback()
            found = _library_recording(session, body.recording_mbid)
            if found is None:
                raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
            recording, track = found
            recording_id = recording.id
        except MusicBrainzError as e:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
        else:
            track = _release_track(session, body.release_mbid, body.recording_mbid)
            if track is None:
                # The library's release group has the track with another recording.
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"release group of release {body.release_mbid} has no track of "
                    f"recording {body.recording_mbid}",
                )
            recording_id = track.recording_id
    insert_item(
        session,
        playlist,
        body.position,
        recording_id,
        track.id if track is not None else None,
        None,
    )
    session.commit()
    return playlist_detail(session, settings, id)


@router.delete("/{id}/items", responses=NOT_FOUND)
def remove_playlist_items(
    id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    item_id: Annotated[list[uuid.UUID], Query(min_length=1)],
) -> PlaylistDetail:
    """Remove items (``item_id`` repeated, at least one; duplicates are fine), all or
    none: 404 if any is not an item of this playlist."""
    playlist = get_or_404(session, Playlist, id)
    items = {item.id: item for item in playlist.items}
    if missing := [str(gone) for gone in dict.fromkeys(item_id) if gone not in items]:
        raise not_found(f"playlist_item {', '.join(missing)} not found")
    remove_items(session, playlist, item_id)
    session.commit()
    return playlist_detail(session, settings, id)


@router.put("/{id}/items/order", responses=NOT_FOUND | CONFLICT)
def set_playlist_item_order(
    id: uuid.UUID, body: PlaylistOrderWrite, session: SessionDep, settings: SettingsDep
) -> PlaylistDetail:
    """Put the items in a new order (e.g. after dragging rows): ``item_ids`` lists every
    item of the playlist once (else 422)."""
    playlist = get_or_404(session, Playlist, id)
    items = {item.id: item for item in playlist.items}
    if len(body.item_ids) != len(items) or set(body.item_ids) != set(items):
        raise unprocessable(
            ("item_ids",), "must list every item of the playlist once", None, "value_error"
        )
    renumber(playlist, [items[item_id] for item_id in body.item_ids])
    session.commit()
    return playlist_detail(session, settings, id)
