"""EP's catalogue and radio as Subsonic artists, albums and songs (see ``ep.subsonic``).

Two music folders: ``LIBRARY`` and ``RADIO``.

Library: a track is a song when its recording plays (has a ``file`` or ``slice``
source) and its release group is not radio-only (``ep.radio``); an album is a release
group with such a song, and those are its songs. A recording on no release group that
plays and is not radio-only is a song of its lead artist's "Loose tracks" album. An
artist is one credited on an album, or the lead artist of a loose recording.

Radio-only recordings stay out, as in the app's browse lists, except those a playlist
holds (as a recording, or through a radio entry matched to it): players drop playlist
items that are no song they synced. Such a recording plays as a radio excerpt (cut out of
the episode); its radio-only album has only the songs that playlists hold.

Radio: a show is an artist, an episode with an audio file an album, with one song: the
whole episode. Tracklist entries are not songs of their own: a matched entry in a
playlist is its recording's song (``ep.subsonic.playlists``); an unmatched one (that no
player synced) is a ``Kind.episode_track`` song.

Lists come from ``album_rows``, ``song_rows`` and ``artist_rows`` (one statement each,
``UNION ALL`` of the kinds, with the columns to filter, sort and page by); the rows are
then loaded by key (``load_albums``, ``load_songs``, ``load_artists``) in a fixed number
of statements.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ColumnElement, and_, case, exists, func, literal, null, or_
from sqlalchemy.orm import aliased, joinedload, selectinload
from sqlmodel import Session, col, select

from ep.matching.normalize import unaccent
from ep.models import (
    Artist,
    ArtistCredit,
    ArtistCreditName,
    EntityType,
    Note,
    PlaylistItem,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    ReleaseGroup,
    ReleaseGroupType,
    Source,
    SourceKind,
    Track,
    rel,
)
from ep.radio import radio_only_recording, radio_only_release_group
from ep.settings import Settings
from ep.subsonic.media import Media, recording_media, source_media
from ep.subsonic.protocol import Kind, make_id

LIBRARY = 1
RADIO = 2
MUSIC_FOLDERS = [{"id": LIBRARY, "name": "Library"}, {"id": RADIO, "name": "Radio"}]
LOOSE_TRACKS = "Loose tracks"

Key = tuple[Kind, uuid.UUID]


# What is in the library (SQL)


def _playable(recording_id: Any) -> ColumnElement[bool]:
    """SQL: the recording has a file (or a range of one) to play."""
    source = aliased(Source)
    return exists().where(
        col(source.recording_id) == recording_id,
        col(source.kind).in_([SourceKind.file, SourceKind.slice]),
    )


def _in_playlist(recording_id: Any) -> ColumnElement[bool]:
    """SQL: a playlist holds the recording, or a radio entry matched to it."""
    item, entry_item, entry = (
        aliased(PlaylistItem),
        aliased(PlaylistItem),
        aliased(RadioEpisodeTrack),
    )
    return or_(
        exists().where(col(item.recording_id) == recording_id),
        exists().where(
            col(entry.recording_id) == recording_id,
            col(entry_item.episode_track_id) == col(entry.id),
        ),
    )


def _library_track(track: Any) -> ColumnElement[bool]:
    """SQL: the track (``Track`` or an alias of it) is a song: it plays, and its album is
    not radio-only unless a playlist holds the recording."""
    return and_(
        _playable(col(track.recording_id)),
        or_(
            ~radio_only_release_group(col(track.release_group_id)),
            _in_playlist(col(track.recording_id)),
        ),
    )


def _library_album(release_group_id: Any) -> ColumnElement[bool]:
    track = aliased(Track)
    return exists().where(col(track.release_group_id) == release_group_id, _library_track(track))


def _loose_recording(recording_id: Any) -> ColumnElement[bool]:
    track = aliased(Track)
    return and_(
        ~exists().where(col(track.recording_id) == recording_id),
        _playable(recording_id),
        or_(~radio_only_recording(recording_id), _in_playlist(recording_id)),
    )


def _library_albums() -> sa.CTE:
    """The library's albums: ``id``, ``artist_credit_id``."""
    return (
        select(col(ReleaseGroup.id).label("id"), col(ReleaseGroup.artist_credit_id))
        .where(_library_album(col(ReleaseGroup.id)))
        .cte("library_album")
    )


def _loose() -> sa.CTE:
    """The loose recordings: ``recording_id`` and the lead artist's ``artist_id``."""
    return (
        select(
            col(Recording.id).label("recording_id"),
            col(ArtistCreditName.artist_id).label("artist_id"),
        )
        .join(
            ArtistCreditName,
            and_(
                col(ArtistCreditName.artist_credit_id) == col(Recording.artist_credit_id),
                col(ArtistCreditName.position) == 0,
            ),
        )
        .where(_loose_recording(col(Recording.id)))
        .cte("loose")
    )


def _year(date: Any) -> ColumnElement[int]:
    return case(
        (date.regexp_match(r"^\d{4}"), sa.cast(func.substr(date, 1, 4), sa.Integer)),
        else_=null(),
    )


def album_rows() -> sa.Subquery:
    """Every album: ``kind``, ``id``, ``name``, ``artist``, ``created``, ``year``,
    ``folder``."""
    library, loose = _library_albums(), _loose()
    release_groups = (
        sa.select(
            literal(Kind.album.value, sa.Text).label("kind"),
            col(ReleaseGroup.id).label("id"),
            col(ReleaseGroup.title).label("name"),
            col(ArtistCredit.name).label("artist"),
            col(ReleaseGroup.created_at).label("created"),
            _year(col(ReleaseGroup.date)).label("year"),
            literal(LIBRARY).label("folder"),
        )
        .join(library, library.c.id == col(ReleaseGroup.id))
        .join(ArtistCredit, col(ArtistCredit.id) == col(ReleaseGroup.artist_credit_id))
    )
    loose_albums = (
        sa.select(
            literal(Kind.loose.value, sa.Text),
            col(Artist.id),
            literal(LOOSE_TRACKS, sa.Text),
            col(Artist.name),
            func.max(col(Recording.created_at)),
            sa.cast(null(), sa.Integer),
            literal(LIBRARY),
        )
        .select_from(loose)
        .join(Artist, col(Artist.id) == loose.c.artist_id)
        .join(Recording, col(Recording.id) == loose.c.recording_id)
        .group_by(col(Artist.id), col(Artist.name))
    )
    episodes = (
        sa.select(
            literal(Kind.episode.value, sa.Text),
            col(RadioEpisode.id),
            col(RadioEpisode.name),
            col(RadioShow.name),
            func.coalesce(col(RadioEpisode.broadcast_at), col(RadioEpisode.created_at)),
            sa.cast(func.extract("year", col(RadioEpisode.broadcast_at)), sa.Integer),
            literal(RADIO),
        )
        .join(RadioShow, col(RadioShow.id) == col(RadioEpisode.show_id))
        .where(col(RadioEpisode.source_id).is_not(None))
    )
    return sa.union_all(release_groups, loose_albums, episodes).subquery("albums")


def song_rows() -> sa.Subquery:
    """Every song but radio entries: ``kind``, ``id``, ``folder``."""
    library, loose = _library_albums(), _loose()
    tracks = (
        select(
            literal(Kind.track.value, sa.Text).label("kind"),
            col(Track.id).label("id"),
            literal(LIBRARY).label("folder"),
        )
        .join(library, library.c.id == col(Track.release_group_id))
        .where(_library_track(Track))
    )
    loose_songs = select(
        literal(Kind.recording.value, sa.Text), loose.c.recording_id, literal(LIBRARY)
    )
    episodes = select(
        literal(Kind.episode_song.value, sa.Text), col(RadioEpisode.id), literal(RADIO)
    ).where(col(RadioEpisode.source_id).is_not(None))
    return sa.union_all(tracks, loose_songs, episodes).subquery("songs")


def artist_rows() -> sa.Subquery:
    """Every artist: ``kind``, ``id``, ``name``, ``sort_name``, ``album_count``,
    ``folder``."""
    library, loose = _library_albums(), _loose()
    credit_name = aliased(ArtistCreditName)
    credited = (
        select(
            col(credit_name.artist_id).label("artist_id"),
            func.count(func.distinct(library.c.id)).label("n"),
        )
        .join(library, library.c.artist_credit_id == col(credit_name.artist_credit_id))
        .group_by(col(credit_name.artist_id))
        .subquery()
    )
    loose_artists = select(loose.c.artist_id).distinct().subquery()
    album_count = func.coalesce(credited.c.n, 0) + case(
        (loose_artists.c.artist_id.is_not(None), 1), else_=0
    )
    artists = (
        sa.select(
            literal(Kind.artist.value, sa.Text).label("kind"),
            col(Artist.id).label("id"),
            col(Artist.name).label("name"),
            col(Artist.sort_name).label("sort_name"),
            album_count.label("album_count"),
            literal(LIBRARY).label("folder"),
        )
        .outerjoin(credited, credited.c.artist_id == col(Artist.id))
        .outerjoin(loose_artists, loose_artists.c.artist_id == col(Artist.id))
        .where(or_(credited.c.artist_id.is_not(None), loose_artists.c.artist_id.is_not(None)))
    )
    episodes = (
        select(col(RadioEpisode.show_id).label("show_id"), func.count().label("n"))
        .where(col(RadioEpisode.source_id).is_not(None))
        .group_by(col(RadioEpisode.show_id))
        .subquery()
    )
    shows = sa.select(
        literal(Kind.show.value, sa.Text),
        col(RadioShow.id),
        col(RadioShow.name),
        col(RadioShow.name),
        episodes.c.n,
        literal(RADIO),
    ).join(episodes, episodes.c.show_id == col(RadioShow.id))
    return sa.union_all(artists, shows).subquery("artists")


def in_folder(rows: sa.Subquery, folder: int | None) -> ColumnElement[bool]:
    return rows.c.folder == folder if folder is not None else sa.true()


def keys_of(rows: Iterable[Any]) -> list[Key]:
    return [(Kind(row.kind), row.id) for row in rows]


def existing(session: Session, rows: sa.Subquery, keys: Sequence[Key]) -> list[Key]:
    """Those of ``keys`` that are rows of ``rows`` (``album_rows``, ...), in order."""
    if not keys:
        return []
    query = sa.select(rows.c.kind, rows.c.id).where(rows.c.id.in_([id for _, id in keys]))
    found = set(keys_of(session.connection().execute(query)))
    return [key for key in keys if key in found]


def _by_kind(keys: Iterable[Key]) -> dict[Kind, list[uuid.UUID]]:
    ids: dict[Kind, list[uuid.UUID]] = defaultdict(list)
    for kind, id in keys:
        ids[kind].append(id)
    return ids


# Notes


def note_texts(
    session: Session, entity_type: EntityType, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The notes of these entities as plain text (links as their display text)."""
    ids = set(ids)
    if not ids:
        return {}
    rows = session.exec(
        select(col(Note.entity_id), func.ep_note_text(col(Note.body))).where(
            col(Note.entity_type) == entity_type, col(Note.entity_id).in_(ids)
        )
    )
    return {id: text for id, text in rows}


def joined(*texts: str | None) -> str | None:
    """Non-empty texts, as paragraphs; None if there is none."""
    parts = [text.strip() for text in texts if text and text.strip()]
    return "\n\n".join(parts) if parts else None


# Artists


def index_letter(sort_name: str) -> str:
    first = unaccent(sort_name.strip())[:1].upper()
    return first if first.isalpha() else "#"


def artist_dict(row: Any, image: bool = False) -> dict[str, Any]:
    kind = Kind(row.kind)
    return {
        "id": make_id(kind, row.id),
        "name": row.name,
        "sortName": row.sort_name,
        "albumCount": row.album_count,
        "coverArt": make_id(kind, row.id) if image else None,
    }


def load_artists(session: Session, rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Artists of ``artist_rows`` rows (shows with their image)."""
    show_ids = [row.id for row in rows if row.kind == Kind.show]
    with_image = (
        set(
            session.exec(
                select(RadioShow.id).where(
                    col(RadioShow.id).in_(show_ids), col(RadioShow.image_uri).is_not(None)
                )
            )
        )
        if show_ids
        else set()
    )
    return [artist_dict(row, row.id in with_image) for row in rows]


def artists_by_id(session: Session, keys: Sequence[Key]) -> list[dict[str, Any]]:
    """Artists by key, in order; those that are none left out."""
    if not keys:
        return []
    artists = artist_rows()
    rows = {
        (Kind(row.kind), row.id): row
        for row in session.connection().execute(
            sa.select(artists).where(artists.c.id.in_([id for _, id in keys]))
        )
    }
    return load_artists(session, [rows[key] for key in keys if key in rows])


# Albums


def _credit_artists(credit: ArtistCredit) -> list[dict[str, Any]]:
    return [
        {"id": make_id(Kind.artist, name.artist_id), "name": name.credited_name}
        for name in credit.names
    ]


def _first_artist_id(credit: ArtistCredit) -> str | None:
    return make_id(Kind.artist, credit.names[0].artist_id) if credit.names else None


def year_of(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def _seconds(ms: int | None) -> int:
    return (ms or 0) // 1000


def _release_type(type: ReleaseGroupType) -> str:
    return "EP" if type is ReleaseGroupType.ep else type.value.capitalize()


def _episode_cover(episode: RadioEpisode) -> str | None:
    if episode.image_uri:
        return make_id(Kind.episode, episode.id)
    if episode.show.image_uri:
        return make_id(Kind.show, episode.show_id)
    return None


def _album(
    id: str,
    name: str,
    artist: str,
    artist_id: str | None,
    artists: list[dict[str, Any]],
    song_count: int,
    duration_ms: int | None,
    created: datetime,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "id": id,
        "name": name,
        "title": name,
        "album": name,
        "artist": artist,
        "artistId": artist_id,
        "parent": artist_id,
        "isDir": True,
        "songCount": song_count,
        "duration": _seconds(duration_ms),
        "created": created,
        "artists": artists,
        "displayArtist": artist,
        **fields,
    }


def load_albums(session: Session, keys: Sequence[Key]) -> list[dict[str, Any]]:
    """Albums by key (each known to be one), in order."""
    ids = _by_kind(keys)
    albums: dict[Key, dict[str, Any]] = {}
    if release_group_ids := ids[Kind.album]:
        counts = {
            id: (n, length)
            for id, n, length in session.exec(
                select(
                    col(Track.release_group_id),
                    func.count(),
                    func.sum(func.coalesce(col(Recording.length_ms), 0)),
                )
                .join(Recording, col(Recording.id) == col(Track.recording_id))
                .where(
                    col(Track.release_group_id).in_(release_group_ids),
                    _library_track(Track),
                )
                .group_by(col(Track.release_group_id))
            )
        }
        for release_group in session.exec(
            select(ReleaseGroup)
            .where(col(ReleaseGroup.id).in_(release_group_ids))
            .options(
                joinedload(rel(ReleaseGroup.artist_credit)).selectinload(rel(ArtistCredit.names))
            )
        ).unique():
            n, length = counts.get(release_group.id, (0, 0))
            credit = release_group.artist_credit
            albums[(Kind.album, release_group.id)] = _album(
                make_id(Kind.album, release_group.id),
                release_group.title,
                credit.name,
                _first_artist_id(credit),
                _credit_artists(credit),
                n,
                length,
                release_group.created_at,
                coverArt=(
                    make_id(Kind.album, release_group.id) if release_group.cover_uri else None
                ),
                year=year_of(release_group.date),
                musicBrainzId=str(release_group.mbid) if release_group.mbid else None,
                isCompilation=release_group.type is ReleaseGroupType.compilation,
                releaseTypes=[_release_type(release_group.type)],
            )
    if artist_ids := ids[Kind.loose]:
        loose = _loose()
        rows = session.connection().execute(
            sa.select(
                col(Artist.id),
                col(Artist.name),
                func.count(),
                func.sum(func.coalesce(col(Recording.length_ms), 0)),
                func.max(col(Recording.created_at)),
            )
            .select_from(loose)
            .join(Artist, col(Artist.id) == loose.c.artist_id)
            .join(Recording, col(Recording.id) == loose.c.recording_id)
            .where(col(Artist.id).in_(artist_ids))
            .group_by(col(Artist.id), col(Artist.name))
        )
        for artist_id, name, n, length, created in rows:
            artist = make_id(Kind.artist, artist_id)
            albums[(Kind.loose, artist_id)] = _album(
                make_id(Kind.loose, artist_id),
                LOOSE_TRACKS,
                name,
                artist,
                [{"id": artist, "name": name}],
                n,
                length,
                created,
            )
    if episode_ids := ids[Kind.episode]:
        for episode in session.exec(
            select(RadioEpisode)
            .where(col(RadioEpisode.id).in_(episode_ids))
            .options(joinedload(rel(RadioEpisode.show)), joinedload(rel(RadioEpisode.source)))
        ):
            show = make_id(Kind.show, episode.show_id)
            albums[(Kind.episode, episode.id)] = _album(
                make_id(Kind.episode, episode.id),
                episode.name,
                episode.show.name,
                show,
                [{"id": show, "name": episode.show.name}],
                1,
                episode.source.duration_ms if episode.source else None,
                episode.broadcast_at or episode.created_at,
                coverArt=_episode_cover(episode),
                year=episode.broadcast_at.year if episode.broadcast_at else None,
            )
    return [albums[key] for key in keys if key in albums]


def albums_of_artist(session: Session, key: Key) -> list[Key]:
    """The albums of an artist (by date) or a show (newest first)."""
    kind, id = key
    albums = album_rows()
    if kind is Kind.show:
        episode_ids = select(RadioEpisode.id).where(col(RadioEpisode.show_id) == id)
        where = and_(albums.c.kind == Kind.episode.value, albums.c.id.in_(episode_ids))
        order = [albums.c.created.desc(), albums.c.id]
    else:
        credited = (
            select(ReleaseGroup.id)
            .join(
                ArtistCreditName,
                col(ArtistCreditName.artist_credit_id) == col(ReleaseGroup.artist_credit_id),
            )
            .where(col(ArtistCreditName.artist_id) == id)
        )
        where = or_(
            and_(albums.c.kind == Kind.album.value, albums.c.id.in_(credited)),
            and_(albums.c.kind == Kind.loose.value, albums.c.id == id),
        )
        # Loose tracks last.
        order = [
            (albums.c.kind == Kind.loose.value),
            albums.c.year.asc().nulls_last(),
            func.lower(albums.c.name),
            albums.c.id,
        ]
    return keys_of(
        session.connection().execute(
            sa.select(albums.c.kind, albums.c.id).where(where).order_by(*order)
        )
    )


def songs_of_album(session: Session, key: Key) -> list[Key]:
    kind, id = key
    if kind is Kind.episode:
        return [(Kind.episode_song, id)]
    if kind is Kind.loose:
        loose = _loose()
        ids = session.exec(
            select(loose.c.recording_id)
            .join(Recording, col(Recording.id) == loose.c.recording_id)
            .where(loose.c.artist_id == id)
            .order_by(func.lower(col(Recording.title)), col(Recording.id))
        )
        return [(Kind.recording, recording_id) for recording_id in ids]
    ids = session.exec(
        select(Track.id)
        .where(col(Track.release_group_id) == id, _library_track(Track))
        .order_by(col(Track.disc), col(Track.position))
    )
    return [(Kind.track, track_id) for track_id in ids]


def album_info(session: Session, key: Key) -> str | None:
    kind, id = key
    if kind is Kind.album:
        return note_texts(session, EntityType.release_group, [id]).get(id)
    if kind is Kind.episode:
        episode = session.get(RadioEpisode, id)
        if episode is not None:
            note = note_texts(session, EntityType.radio_episode, [id]).get(id)
            return joined(episode.description, note)
    return None


def artist_info(session: Session, key: Key) -> str | None:
    kind, id = key
    if kind is Kind.artist:
        return note_texts(session, EntityType.artist, [id]).get(id)
    show = session.get(RadioShow, id)
    if show is None:
        return None
    return joined(show.description, note_texts(session, EntityType.radio_show, [id]).get(id))


# Songs


def _song(
    id: str,
    title: str,
    created: datetime,
    media: Media | None,
    *,
    length_ms: int | None = None,
    artist: str | None = None,
    artist_id: str | None = None,
    artists: list[dict[str, Any]] | None = None,
    album: str | None = None,
    album_id: str | None = None,
    album_artist: str | None = None,
    album_artists: list[dict[str, Any]] | None = None,
    cover: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    duration = media.duration_ms if media is not None and media.duration_ms else length_ms
    song: dict[str, Any] = {
        "id": id,
        "parent": album_id,
        "isDir": False,
        "title": title,
        "album": album,
        "artist": artist,
        "albumId": album_id,
        "artistId": artist_id,
        "coverArt": cover,
        "duration": _seconds(duration),
        "created": created,
        "type": "music",
        "mediaType": "song",
        "isVideo": False,
        "artists": artists or [],
        "displayArtist": artist,
        "albumArtists": album_artists or [],
        "displayAlbumArtist": album_artist,
        **fields,
    }
    if media is not None:
        song |= {
            "contentType": media.content_type,
            "suffix": media.suffix,
            "size": media.size,
            "bitRate": media.bit_rate // 1000 if media.bit_rate else None,
            "samplingRate": media.sample_rate,
            "bitDepth": media.bit_depth,
            "channelCount": media.channels,
        }
    return song


def _recording_fields(recording: Recording, comment: str | None) -> dict[str, Any]:
    credit = recording.artist_credit
    return {
        "artist": credit.name,
        "artist_id": _first_artist_id(credit),
        "artists": _credit_artists(credit),
        "length_ms": recording.length_ms,
        "musicBrainzId": str(recording.mbid) if recording.mbid else None,
        "comment": comment,
    }


def _release_group_fields(release_group: ReleaseGroup) -> dict[str, Any]:
    credit = release_group.artist_credit
    return {
        "album": release_group.title,
        "album_id": make_id(Kind.album, release_group.id),
        "album_artist": credit.name,
        "album_artists": _credit_artists(credit),
        "cover": make_id(Kind.album, release_group.id) if release_group.cover_uri else None,
        "year": year_of(release_group.date),
    }


def _episode_fields(episode: RadioEpisode) -> dict[str, Any]:
    show = make_id(Kind.show, episode.show_id)
    return {
        "album": episode.name,
        "album_id": make_id(Kind.episode, episode.id),
        "album_artist": episode.show.name,
        "album_artists": [{"id": show, "name": episode.show.name}],
        "cover": _episode_cover(episode),
        "year": episode.broadcast_at.year if episode.broadcast_at else None,
    }


def _with_credit(*path: Any) -> Any:
    option = joinedload(path[0])
    for step in path[1:]:
        option = option.joinedload(step)
    return option.selectinload(rel(ArtistCredit.names))


def load_songs(session: Session, settings: Settings, keys: Sequence[Key]) -> list[dict[str, Any]]:
    """Songs by key, in order; those that are none left out."""
    ids = _by_kind(keys)
    tracks = (
        session.exec(
            select(Track)
            .where(col(Track.id).in_(ids[Kind.track]))
            .options(
                _with_credit(rel(Track.release_group), rel(ReleaseGroup.artist_credit)),
                _with_credit(rel(Track.recording), rel(Recording.artist_credit)),
            )
        )
        .unique()
        .all()
        if ids[Kind.track]
        else []
    )
    recordings = (
        session.exec(
            select(Recording)
            .where(col(Recording.id).in_(ids[Kind.recording]))
            .options(
                _with_credit(rel(Recording.artist_credit)),
                selectinload(rel(Recording.tracks)).options(
                    _with_credit(rel(Track.release_group), rel(ReleaseGroup.artist_credit))
                ),
            )
        )
        .unique()
        .all()
        if ids[Kind.recording]
        else []
    )
    episodes = (
        session.exec(
            select(RadioEpisode)
            .where(col(RadioEpisode.id).in_(ids[Kind.episode_song]))
            .options(joinedload(rel(RadioEpisode.show)))
        ).all()
        if ids[Kind.episode_song]
        else []
    )
    entries = (
        session.exec(
            select(RadioEpisodeTrack)
            .where(col(RadioEpisodeTrack.id).in_(ids[Kind.episode_track]))
            .options(
                joinedload(rel(RadioEpisodeTrack.episode)).joinedload(rel(RadioEpisode.show)),
                _with_credit(rel(RadioEpisodeTrack.recording), rel(Recording.artist_credit)),
            )
        )
        .unique()
        .all()
        if ids[Kind.episode_track]
        else []
    )
    all_recordings = {t.recording.id: t.recording for t in tracks} | {r.id: r for r in recordings}
    all_recordings |= {e.recording.id: e.recording for e in entries if e.recording is not None}
    media = recording_media(session, all_recordings.values(), settings)
    sources = source_media(
        session,
        [e.source_id for e in episodes if e.source_id]
        + [e.source_id for e in entries if e.source_id],
    )
    notes = note_texts(session, EntityType.recording, all_recordings)
    episode_notes = note_texts(session, EntityType.radio_episode, [e.id for e in episodes])

    songs: dict[Key, dict[str, Any]] = {}
    for track in tracks:
        recording = track.recording
        songs[(Kind.track, track.id)] = _song(
            make_id(Kind.track, track.id),
            track.title or recording.title,
            track.created_at,
            media.get(recording.id),
            **_recording_fields(recording, notes.get(recording.id)),
            **_release_group_fields(track.release_group),
            track=track.position,
            discNumber=track.disc,
        )
    for recording in recordings:
        # On an album: the oldest; else the lead artist's loose tracks.
        on_album = sorted(
            recording.tracks,
            key=lambda t: (t.release_group.date is None, t.release_group.date or "", t.id),
        )
        if on_album:
            album = _release_group_fields(on_album[0].release_group)
        else:
            credit = recording.artist_credit
            lead = credit.names[0] if credit.names else None
            lead_id = make_id(Kind.artist, lead.artist_id) if lead else None
            album = {
                "album": LOOSE_TRACKS,
                "album_id": make_id(Kind.loose, lead.artist_id) if lead else None,
                "album_artist": lead.credited_name if lead else None,
                "album_artists": [{"id": lead_id, "name": lead.credited_name}] if lead else [],
            }
        songs[(Kind.recording, recording.id)] = _song(
            make_id(Kind.recording, recording.id),
            recording.title,
            recording.created_at,
            media.get(recording.id),
            **_recording_fields(recording, notes.get(recording.id)),
            **album,
        )
    for episode in episodes:
        show = make_id(Kind.show, episode.show_id)
        songs[(Kind.episode_song, episode.id)] = _song(
            make_id(Kind.episode_song, episode.id),
            episode.name,
            episode.broadcast_at or episode.created_at,
            sources.get(episode.source_id) if episode.source_id else None,
            artist=episode.show.name,
            artist_id=show,
            artists=[{"id": show, "name": episode.show.name}],
            track=1,
            comment=joined(episode.description, episode_notes.get(episode.id)),
            **_episode_fields(episode),
        )
    for entry in entries:
        recording = entry.recording
        entry_media = sources.get(entry.source_id) if entry.source_id else None
        fields = (
            _recording_fields(recording, notes.get(recording.id))
            if recording is not None
            else {"artist": entry.artist_text}
        )
        songs[(Kind.episode_track, entry.id)] = _song(
            make_id(Kind.episode_track, entry.id),
            recording.title if recording is not None else entry.title_text,
            entry.created_at,
            entry_media,
            **fields,
            **_episode_fields(entry.episode),
            track=entry.position,
        )
    return [songs[key] for key in keys if key in songs]
