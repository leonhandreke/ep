"""The Subsonic endpoints: ``/subsonic/rest/<method>[.view]``, GET or POST (form).

One route takes every method and dispatches by name (``METHODS``); each method is a
plain function of the session, the settings and the parameters that returns the payload
(or a ``Response``: streams and images), run in the thread pool as plain ``def``
endpoints are. Any username and password are accepted (the server is only reachable on
the tailnet). Not in the OpenAPI document: the app does not use it.
"""

from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func
from sqlmodel import Session, col, select

from ep.api.deps import SessionDep, SettingsDep
from ep.matching.normalize import normalize
from ep.matching.search import search
from ep.models import EntityType, Track
from ep.settings import Settings
from ep.subsonic import library, playlists, stream
from ep.subsonic.library import (
    MUSIC_FOLDERS,
    Key,
    album_rows,
    artist_rows,
    in_folder,
    keys_of,
    load_albums,
    load_artists,
    load_songs,
    song_rows,
)
from ep.subsonic.protocol import (
    Kind,
    Params,
    SubsonicError,
    invalid,
    not_found,
    parse_id,
    render,
    render_error,
)

router = APIRouter(prefix="/subsonic/rest", include_in_schema=False)

Method = Callable[[Session, Settings, Params], dict[str, Any] | Response]


def _folder(params: Params) -> int | None:
    folder = params.optional_int("musicFolderId")
    if folder is not None and folder not in (library.LIBRARY, library.RADIO):
        raise not_found(f"music folder {folder}")
    return folder


# System


def ping(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {}


def get_license(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"license": {"valid": True}}


def get_extensions(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {
        "openSubsonicExtensions": [
            {"name": "formPost", "versions": [1]},
            {"name": "transcodeOffset", "versions": [1]},
        ]
    }


def get_music_folders(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"musicFolders": {"musicFolder": MUSIC_FOLDERS}}


def get_user(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    roles = {
        f"{role}Role": role in ("download", "playlist", "coverArt", "stream")
        for role in (
            "admin", "settings", "download", "upload", "playlist", "coverArt", "comment",
            "podcast", "stream", "jukebox", "share", "videoConversion",
        )
    }  # fmt: skip
    name = params.get("username") or params.get("u") or "ep"
    return {
        "user": {
            "username": name,
            "scrobblingEnabled": False,
            **roles,
            "folder": [folder["id"] for folder in MUSIC_FOLDERS],
        }
    }


def get_scan_status(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    songs = song_rows()
    count = session.exec(select(func.count()).select_from(songs)).one()
    return {"scanStatus": {"scanning": False, "count": count}}


# Browsing (ID3)


def _indexed(artists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_letter: dict[str, list[dict[str, Any]]] = {}
    for artist in artists:
        by_letter.setdefault(library.index_letter(artist["sortName"]), []).append(artist)
    return [
        {"name": letter, "artist": by_letter[letter]}
        for letter in sorted(by_letter, key=lambda letter: (letter == "#", letter))
    ]


def _all_artists(session: Session, folder: int | None) -> list[dict[str, Any]]:
    artists = artist_rows()
    rows = (
        session.connection()
        .execute(
            sa.select(artists)
            .where(in_folder(artists, folder))
            .order_by(func.lower(artists.c.sort_name), artists.c.id)
        )
        .all()
    )
    return load_artists(session, rows)


def get_artists(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    artists = _all_artists(session, _folder(params))
    return {"artists": {"ignoredArticles": "", "index": _indexed(artists)}}


def get_indexes(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    artists = _all_artists(session, _folder(params))
    return {"indexes": {"ignoredArticles": "", "lastModified": 0, "index": _indexed(artists)}}


def _artist(session: Session, value: str) -> tuple[Key, dict[str, Any]]:
    key = parse_id(value, Kind.artist, Kind.show)
    found = library.artists_by_id(session, [key])
    if not found:
        raise not_found(f"artist {value}")
    return key, found[0]


def _album_key(session: Session, value: str) -> Key:
    key = parse_id(value, Kind.album, Kind.loose, Kind.episode)
    if not library.existing(session, album_rows(), [key]):
        raise not_found(f"album {value}")
    return key


def get_artist(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    key, artist = _artist(session, params.require("id"))
    albums = load_albums(session, library.albums_of_artist(session, key))
    return {"artist": artist | {"album": albums}}


def get_album(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    key = _album_key(session, params.require("id"))
    [album] = load_albums(session, [key])
    songs = load_songs(session, settings, library.songs_of_album(session, key))
    return {"album": album | {"song": songs}}


def get_song(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    value = params.require("id")
    key = parse_id(value, Kind.track, Kind.recording, Kind.episode_song, Kind.episode_track)
    songs = load_songs(session, settings, [key])
    if not songs:
        raise not_found(f"song {value}")
    return {"song": songs[0]}


def get_music_directory(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    value = params.require("id")
    kind, _ = parse_id(value)
    if kind in (Kind.artist, Kind.show):
        key, artist = _artist(session, value)
        albums = load_albums(session, library.albums_of_artist(session, key))
        return {"directory": {"id": artist["id"], "name": artist["name"], "child": albums}}
    key = _album_key(session, value)
    [album] = load_albums(session, [key])
    songs = load_songs(session, settings, library.songs_of_album(session, key))
    return {
        "directory": {
            "id": album["id"],
            "name": album["name"],
            "parent": album["artistId"],
            "child": songs,
        }
    }


def get_artist_info(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    key, _ = _artist(session, params.require("id"))
    return {"biography": library.artist_info(session, key)}


def get_album_info(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    key = _album_key(session, params.require("id"))
    return {"notes": library.album_info(session, key)}


# Lists


def _album_list(session: Session, params: Params) -> list[dict[str, Any]]:
    albums = album_rows()
    size = params.integer("size", 10, 1, 500)
    offset = params.integer("offset", 0)
    query = sa.select(albums.c.kind, albums.c.id).where(in_folder(albums, _folder(params)))
    match params.require("type"):
        case "random":
            query = query.order_by(func.random())
        case "newest":
            query = query.order_by(albums.c.created.desc(), albums.c.id)
        case "alphabeticalByName":
            query = query.order_by(func.lower(albums.c.name), albums.c.id)
        case "alphabeticalByArtist":
            query = query.order_by(
                func.lower(albums.c.artist), func.lower(albums.c.name), albums.c.id
            )
        case "byYear":
            low = params.integer("fromYear", 0)
            high = params.integer("toYear", 9999)
            query = query.where(albums.c.year.between(min(low, high), max(low, high)))
            year = albums.c.year.asc() if low <= high else albums.c.year.desc()
            query = query.order_by(year, func.lower(albums.c.name), albums.c.id)
        case "recent" | "frequent" | "highest" | "starred" | "byGenre":
            # No play counts, ratings, stars or genres.
            return []
        case other:
            raise invalid(f"unknown album list type {other}")
    keys = keys_of(session.connection().execute(query.limit(size).offset(offset)))
    return load_albums(session, keys)


def get_album_list2(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"albumList2": {"album": _album_list(session, params)}}


def get_album_list(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"albumList": {"album": _album_list(session, params)}}


def get_random_songs(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    songs = song_rows()
    size = params.integer("size", 10, 1, 500)
    query = sa.select(songs.c.kind, songs.c.id).where(in_folder(songs, _folder(params)))
    keys = keys_of(session.connection().execute(query.order_by(func.random()).limit(size)))
    return {"randomSongs": {"song": load_songs(session, settings, keys)}}


# Search


def _search(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    """Everything (paged) for an empty query, as clients ask when they sync; else
    ``ep.matching.search`` (ranked) per type."""
    query = (params.get("query") or "").strip().strip('"').strip()
    folder = _folder(params)
    counts = {
        what: (params.integer(f"{what}Count", 20, 0, 1000), params.integer(f"{what}Offset", 0))
        for what in ("artist", "album", "song")
    }
    if not normalize(query):
        return _search_all(session, settings, folder, counts)

    def hits(types: list[EntityType], what: str) -> list[Any]:
        count, offset = counts[what]
        if count == 0:
            return []
        return search(session, query, types, limit=count + offset)[offset:]

    artist_keys: list[Key] = [
        (Kind.artist if hit.type is EntityType.artist else Kind.show, hit.entity.id)
        for hit in hits([EntityType.artist, EntityType.radio_show], "artist")
    ]
    album_keys: list[Key] = [
        (Kind.album if hit.type is EntityType.release_group else Kind.episode, hit.entity.id)
        for hit in hits([EntityType.release_group, EntityType.radio_episode], "album")
    ]
    recording_ids = [hit.entity.id for hit in hits([EntityType.recording], "song")]
    song_keys = _recording_songs(session, recording_ids)
    artists = library.artists_by_id(session, artist_keys)
    album_keys = library.existing(session, album_rows(), album_keys)
    song_keys = library.existing(session, song_rows(), song_keys)
    if folder is not None:
        artists = [
            a for a in artists if (a["id"].startswith(Kind.show.value)) == (folder == library.RADIO)
        ]
        album_keys = [k for k in album_keys if (k[0] is Kind.episode) == (folder == library.RADIO)]
        song_keys = [k for k in song_keys if folder == library.LIBRARY]
    return {
        "artist": artists,
        "album": load_albums(session, album_keys),
        "song": load_songs(session, settings, song_keys[: counts["song"][0]]),
    }


def _recording_songs(session: Session, recording_ids: list[Any]) -> list[Key]:
    """The songs of recordings: their tracks, or the recording itself if it has none."""
    if not recording_ids:
        return []
    tracks: dict[Any, list[Any]] = {}
    for recording_id, track_id in session.exec(
        select(Track.recording_id, Track.id)
        .where(col(Track.recording_id).in_(recording_ids))
        .order_by(col(Track.created_at), col(Track.id))
    ):
        tracks.setdefault(recording_id, []).append(track_id)
    keys: list[Key] = []
    for recording_id in recording_ids:
        if recording_id in tracks:
            keys += [(Kind.track, track_id) for track_id in tracks[recording_id]]
        else:
            keys.append((Kind.recording, recording_id))
    return keys


def _search_all(
    session: Session, settings: Settings, folder: int | None, counts: dict[str, tuple[int, int]]
) -> dict[str, Any]:
    result: dict[str, Any] = {"artist": [], "album": [], "song": []}
    if (count := counts["artist"])[0]:
        artists = artist_rows()
        rows = (
            session.connection()
            .execute(
                sa.select(artists)
                .where(in_folder(artists, folder))
                .order_by(artists.c.kind, artists.c.id)
                .limit(count[0])
                .offset(count[1])
            )
            .all()
        )
        result["artist"] = load_artists(session, rows)
    if (count := counts["album"])[0]:
        albums = album_rows()
        keys = keys_of(
            session.connection().execute(
                sa.select(albums.c.kind, albums.c.id)
                .where(in_folder(albums, folder))
                .order_by(albums.c.kind, albums.c.id)
                .limit(count[0])
                .offset(count[1])
            )
        )
        result["album"] = load_albums(session, keys)
    if (count := counts["song"])[0]:
        songs = song_rows()
        keys = keys_of(
            session.connection().execute(
                sa.select(songs.c.kind, songs.c.id)
                .where(in_folder(songs, folder))
                .order_by(songs.c.kind, songs.c.id)
                .limit(count[0])
                .offset(count[1])
            )
        )
        result["song"] = load_songs(session, settings, keys)
    return result


def search3(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"searchResult3": _search(session, settings, params)}


def search2(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {"searchResult2": _search(session, settings, params)}


# What EP does not have: answered empty, writes accepted and ignored


def _empty(key: str) -> Method:
    def method(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
        return {key: {}}

    return method


def _ignored(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
    return {}


def _with_key(key: str, method: Method) -> Method:
    def wrapped(session: Session, settings: Settings, params: Params) -> dict[str, Any]:
        result = method(session, settings, params)
        assert isinstance(result, dict)
        return {key: result}

    return wrapped


METHODS: dict[str, Method] = {
    "ping": ping,
    "getLicense": get_license,
    "getOpenSubsonicExtensions": get_extensions,
    "getMusicFolders": get_music_folders,
    "getUser": get_user,
    "getScanStatus": get_scan_status,
    "startScan": get_scan_status,
    "getArtists": get_artists,
    "getIndexes": get_indexes,
    "getArtist": get_artist,
    "getAlbum": get_album,
    "getSong": get_song,
    "getMusicDirectory": get_music_directory,
    "getArtistInfo": _with_key("artistInfo", get_artist_info),
    "getArtistInfo2": _with_key("artistInfo2", get_artist_info),
    "getAlbumInfo": _with_key("albumInfo", get_album_info),
    "getAlbumInfo2": _with_key("albumInfo", get_album_info),
    "getAlbumList": get_album_list,
    "getAlbumList2": get_album_list2,
    "getRandomSongs": get_random_songs,
    "search2": search2,
    "search3": search3,
    "stream": stream.stream,
    "download": stream.stream,
    "getCoverArt": stream.cover_art,
    "getPlaylists": playlists.get_playlists,
    "getPlaylist": playlists.get_playlist,
    "createPlaylist": playlists.create_playlist,
    "updatePlaylist": playlists.update_playlist,
    "deletePlaylist": playlists.delete_playlist,
    "getGenres": _empty("genres"),
    "getSongsByGenre": _empty("songsByGenre"),
    "getStarred": _empty("starred"),
    "getStarred2": _empty("starred2"),
    "getNowPlaying": _empty("nowPlaying"),
    "getTopSongs": _empty("topSongs"),
    "getSimilarSongs": _empty("similarSongs"),
    "getSimilarSongs2": _empty("similarSongs2"),
    "getLyrics": _empty("lyrics"),
    "getInternetRadioStations": _empty("internetRadioStations"),
    "getPodcasts": _empty("podcasts"),
    "getNewestPodcasts": _empty("newestPodcasts"),
    "getBookmarks": _empty("bookmarks"),
    "getShares": _empty("shares"),
    "getPlayQueue": _ignored,
    "savePlayQueue": _ignored,
    "scrobble": _ignored,
    "star": _ignored,
    "unstar": _ignored,
    "setRating": _ignored,
}


@router.api_route("/{method}", methods=["GET", "POST"])
async def subsonic(
    method: str, request: Request, session: SessionDep, settings: SettingsDep
) -> Response:
    params = await Params.of(request)
    name = method.removesuffix(".view")
    try:
        if (handler := METHODS.get(name)) is None:
            raise SubsonicError(0, f"unknown method {name}")
        result = await run_in_threadpool(handler, session, settings, params)
    except SubsonicError as error:
        session.rollback()
        return render_error(params, error)
    if isinstance(result, Response):
        return result
    return render(params, result)
