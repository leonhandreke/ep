"""The Subsonic API (``ep.subsonic``): protocol, the catalogue and radio as artists, albums
and songs, streams, covers, notes and playlists."""

import json
import subprocess
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.models import Source, SourceKind
from tests.helpers import make_artist, make_recording, make_track, post, radio_episode

PNG = (Path(__file__).parent / "fixtures" / "cover.png").read_bytes()
NS = "{http://subsonic.org/restapi}"


def call(client: TestClient, method: str, **params: Any) -> dict[str, Any]:
    """A JSON call that must succeed; the payload inside the envelope."""
    response = client.get(
        f"/subsonic/rest/{method}.view",
        params={"u": "me", "p": "x", "c": "test", "v": "1.16.1", "f": "json", **params},
    )
    assert response.status_code == 200, response.text
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok", body
    return body


def fail(client: TestClient, method: str, **params: Any) -> int:
    """A JSON call that must fail; the error code."""
    response = client.get(f"/subsonic/rest/{method}", params={"f": "json", **params})
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed", body
    return body["error"]["code"]


def search(client: TestClient, query: str, **params: Any) -> dict[str, Any]:
    """search3's result (an empty query: everything, paged, as clients sync)."""
    return call(client, "search3", query=query, **params)["searchResult3"]


@pytest.fixture
def lib(library: dict[str, Any], client: TestClient) -> dict[str, Any]:
    """The ``library`` fixture with ids: Evangeline on an album (album.flac), Ruth Marie
    loose (song.mp3), two Limbos without sources."""
    [song] = [s for s in search(client, "", songCount=50)["song"] if s["title"] == "Evangeline"]
    return library | {"evangeline_song": song}


def test_protocol(client: TestClient) -> None:
    body = call(client, "ping")
    assert body["version"] == "1.16.1" and body["openSubsonic"] is True and body["type"] == "ep"
    # XML by default, with or without .view, by GET or POST (formPost).
    response = client.get("/subsonic/rest/ping")
    root = ET.fromstring(response.content)
    assert root.tag == f"{NS}subsonic-response" and root.get("status") == "ok"
    response = client.post("/subsonic/rest/getMusicFolders.view", data={"f": "json", "u": "x"})
    folders = response.json()["subsonic-response"]["musicFolders"]["musicFolder"]
    assert [f["name"] for f in folders] == ["Library", "Radio"]
    # JSONP.
    response = client.get("/subsonic/rest/ping", params={"f": "jsonp", "callback": "cb"})
    assert response.text.startswith("cb(") and response.text.endswith(");")
    assert json.loads(response.text[3:-2])["subsonic-response"]["status"] == "ok"
    extensions = call(client, "getOpenSubsonicExtensions")["openSubsonicExtensions"]
    assert {e["name"] for e in extensions} == {"formPost", "transcodeOffset"}
    assert fail(client, "noSuchMethod") == 0
    assert fail(client, "getAlbum") == 10
    assert fail(client, "getAlbum", id=f"al-{uuid.uuid4()}") == 70
    assert fail(client, "getAlbum", id="garbage") == 70
    # Not in the app's API document.
    paths = client.get("/openapi.json").json()["paths"]
    assert not any(path.startswith("/subsonic") for path in paths)


def test_library(client: TestClient, lib: dict[str, Any]) -> None:
    index = call(client, "getArtists", musicFolderId=1)["artists"]["index"]
    artists = {a["name"]: a for i in index for a in i["artist"]}
    # YMO's recordings have nothing to play: not in the library.
    assert set(artists) == {"Cocteau Twins", "Mark Kozelek"}
    assert [i["name"] for i in index] == ["C", "M"]
    cocteau = artists["Cocteau Twins"]
    assert cocteau["id"] == f"ar-{lib['cocteau']['id']}" and cocteau["albumCount"] == 1

    artist = call(client, "getArtist", id=cocteau["id"])["artist"]
    [album] = artist["album"]
    assert album["name"] == "Four-Calendar Café" and album["songCount"] == 1
    assert album["artistId"] == cocteau["id"] and album["duration"] == 262

    album = call(client, "getAlbum", id=album["id"])["album"]
    [song] = album["song"]
    assert song["title"] == "Evangeline" and song["track"] == 1 and song["discNumber"] == 1
    assert song["albumId"] == album["id"] and song["artistId"] == cocteau["id"]
    assert song["suffix"] == "flac" and song["duration"] == 6 and song["size"] > 0
    assert song["id"].startswith("tr-")
    assert call(client, "getSong", id=song["id"])["song"] == song

    # Loose recordings: an album of their lead artist's.
    kozelek = call(client, "getArtist", id=artists["Mark Kozelek"]["id"])["artist"]
    [loose] = kozelek["album"]
    assert loose["name"] == "Loose tracks" and loose["id"] == f"la-{lib['kozelek']['id']}"
    [ruth] = call(client, "getAlbum", id=loose["id"])["album"]["song"]
    assert ruth["title"] == "Ruth Marie" and ruth["id"] == f"rc-{lib['ruth']['id']}"
    assert ruth["suffix"] == "mp3" and ruth["albumId"] == loose["id"]

    # Directory browsing: the same tree.
    directory = call(client, "getMusicDirectory", id=cocteau["id"])["directory"]
    assert [c["title"] for c in directory["child"]] == ["Four-Calendar Café"]
    directory = call(client, "getMusicDirectory", id=album["id"])["directory"]
    assert [c["title"] for c in directory["child"]] == ["Evangeline"]
    assert call(client, "getIndexes")["indexes"]["index"]


def test_lists_and_search(client: TestClient, lib: dict[str, Any], session: Session) -> None:
    radio_episode(session, "ep://audio/song.mp3", [])
    # A quoted empty query is empty too.
    everything = search(client, '""', artistCount=10, albumCount=10, songCount=10)
    names = {a["name"] for a in everything["artist"]}
    assert names == {"Cocteau Twins", "Mark Kozelek", "Late Night Tapes"}
    names = {a["name"] for a in everything["album"]}
    assert names == {"Four-Calendar Café", "Loose tracks", "Episode night"}
    names = {s["title"] for s in everything["song"]}
    assert names == {"Evangeline", "Ruth Marie", "Episode night"}
    # Paged.
    first = search(client, "", songCount=2, artistCount=0, albumCount=0)
    rest = search(client, "", songCount=2, songOffset=2, artistCount=0, albumCount=0)
    assert len(first["song"]) == 2 and len(rest["song"]) == 1 and first["artist"] == []
    assert {s["id"] for s in first["song"] + rest["song"]} == {s["id"] for s in everything["song"]}
    radio_only = search(client, "", musicFolderId=2, songCount=10)
    assert [s["title"] for s in radio_only["song"]] == ["Episode night"]

    assert [s["title"] for s in search(client, "evangeline")["song"]] == ["Evangeline"]
    assert [a["name"] for a in search(client, "cocteau")["artist"]] == ["Cocteau Twins"]
    assert search(client, "cocteau", musicFolderId=2)["artist"] == []
    assert search(client, "limbo")["song"] == []

    def album_list(type: str, **params: Any) -> list[str]:
        result = call(client, "getAlbumList2", type=type, size=10, **params)["albumList2"]
        return [a["name"] for a in result["album"]]

    # Ruth Marie (Loose tracks) was added after the album; the episode is from 2025.
    assert album_list("newest") == ["Loose tracks", "Four-Calendar Café", "Episode night"]
    assert album_list("alphabeticalByName") == [
        "Episode night",
        "Four-Calendar Café",
        "Loose tracks",
    ]
    assert album_list("starred") == []
    assert album_list("byYear", fromYear=2020, toYear=2030) == ["Episode night"]
    assert len(call(client, "getRandomSongs", size=5)["randomSongs"]["song"]) == 3
    assert call(client, "getScanStatus")["scanStatus"]["count"] == 3


def test_radio(client: TestClient, session: Session, audio_dir: Path) -> None:
    radio_episode(session, "ep://audio/song.mp3", [("Nina Simone", "Sinnerman", None, 0, 1000)])
    index = call(client, "getArtists", musicFolderId=2)["artists"]["index"]
    [show] = [a for i in index for a in i["artist"]]
    assert show["name"] == "Late Night Tapes" and show["id"].startswith("rs-")
    assert show["albumCount"] == 1
    [episode] = call(client, "getArtist", id=show["id"])["artist"]["album"]
    assert episode["name"] == "Episode night" and episode["year"] == 2025
    assert episode["artist"] == "Late Night Tapes" and episode["songCount"] == 1
    # One song: the whole episode, not its tracklist.
    [song] = call(client, "getAlbum", id=episode["id"])["album"]["song"]
    assert song["id"].startswith("es-") and song["title"] == "Episode night"
    assert song["suffix"] == "mp3" and song["contentType"] == "audio/mpeg"
    assert song["artist"] == "Late Night Tapes" and song["albumId"] == episode["id"]
    response = client.get("/subsonic/rest/stream", params={"id": song["id"]})
    assert response.status_code == 200 and response.headers["content-type"] == "audio/mpeg"
    assert response.content == (audio_dir / "song.mp3").read_bytes()
    # Not in the library folder.
    assert call(client, "getArtists", musicFolderId=1)["artists"]["index"] == []


def test_stream_whole_file(client: TestClient, lib: dict[str, Any], audio_dir: Path) -> None:
    song = lib["evangeline_song"]
    response = client.get(
        "/subsonic/rest/stream.view", params={"id": song["id"], "format": "mp3", "maxBitRate": 128}
    )
    assert response.status_code == 200
    assert response.content == (audio_dir / "album.flac").read_bytes()
    response = client.get(
        "/subsonic/rest/download", params={"id": song["id"]}, headers={"Range": "bytes=0-9"}
    )
    assert response.status_code == 206 and len(response.content) == 10
    assert fail(client, "stream", id=f"tr-{uuid.uuid4()}") == 70


def _probe(data: bytes, tmp_path: Path, suffix: str) -> dict[str, Any]:
    """ffprobe's format and streams, and ``decoded``: the seconds ffmpeg decodes."""
    path = tmp_path / f"cut.{suffix}"
    path.write_bytes(data)
    probe = "ffprobe -v error -show_entries format=duration,format_name:stream=codec_name -of json"
    out = subprocess.run([*probe.split(), str(path)], check=True, capture_output=True)
    decode = ["ffmpeg", "-v", "quiet", "-stats", "-i", str(path), "-f", "null", "-"]
    stats = subprocess.run(decode, check=True, capture_output=True, text=True).stderr
    time = stats.replace("\r", "\n").split("time=")[-1].split()[0]
    hours, minutes, seconds = time.split(":")
    decoded = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return json.loads(out.stdout) | {"decoded": decoded}


@pytest.mark.parametrize(
    ("file", "codec", "suffix"),
    [
        ("album.flac", "flac", "oga"),
        ("song.m4a", "aac", "aac"),
        ("song.webm", "opus", "opus"),
        ("song.mp3", "mp3", "mp3"),
    ],
)
def test_stream_range(
    client: TestClient, session: Session, tmp_path: Path, file: str, codec: str, suffix: str
) -> None:
    """A time range of a file is cut out without re-encoding, into a streamable container."""
    rid = uuid.UUID(make_recording(client, make_artist(client))["id"])
    whole = Source(kind=SourceKind.file, uri=f"ep://audio/{file}", codec=codec)
    session.add(whole)
    session.flush()
    cut = Source(kind=SourceKind.slice, parent_id=whole.id, start_ms=500, end_ms=1500)
    cut.recording_id = rid
    session.add(cut)
    session.commit()
    song = call(client, "getSong", id=f"rc-{rid}")["song"]
    assert song["suffix"] == suffix and song["duration"] == 1 and "size" not in song
    response = client.get("/subsonic/rest/stream", params={"id": song["id"]})
    assert response.status_code == 200 and response.headers["content-type"] == song["contentType"]
    probed = _probe(response.content, tmp_path, suffix)
    assert probed["streams"][0]["codec_name"] == codec
    # Opus starts at a packet boundary: up to half a second early.
    assert 0.9 < probed["decoded"] < 1.6
    assert abs(float(probed["format"]["duration"]) - probed["decoded"]) < 0.1
    # timeOffset (transcodeOffset): seconds into the song.
    assert fail(client, "stream", id=song["id"], timeOffset=5) == 0


def test_time_offset_on_whole_file(client: TestClient, lib: dict[str, Any], tmp_path: Path) -> None:
    params = {"id": lib["evangeline_song"]["id"], "timeOffset": 4}
    response = client.get("/subsonic/rest/stream", params=params)
    assert response.status_code == 200 and response.headers["content-type"] == "audio/ogg"
    assert 1.5 < _probe(response.content, tmp_path, "oga")["decoded"] < 2.5


def test_cover_art_and_notes(client: TestClient, lib: dict[str, Any], session: Session) -> None:
    album_id = lib["evangeline_song"]["albumId"]
    rg = album_id.removeprefix("al-")
    assert "coverArt" not in lib["evangeline_song"]
    assert fail(client, "getCoverArt", id=album_id) == 70
    client.put(
        f"/api/covers/release-group/{rg}", content=PNG, headers={"Content-Type": "image/png"}
    )
    song = call(client, "getSong", id=lib["evangeline_song"]["id"])["song"]
    assert song["coverArt"] == album_id
    response = client.get("/subsonic/rest/getCoverArt", params={"id": album_id, "size": 300})
    assert response.status_code == 200 and response.content == PNG

    cocteau = lib["cocteau"]["id"]
    link = f"[[artist:{cocteau}|the radio]]"
    client.put(
        f"/api/notes/recording/{lib['evangeline']['id']}", json={"body": f"Heard on {link}."}
    )
    client.put(f"/api/notes/artist/{cocteau}", json={"body": "From Grangemouth."})
    client.put(f"/api/notes/release_group/{rg}", json={"body": "1993."})
    assert call(client, "getSong", id=song["id"])["song"]["comment"] == "Heard on the radio."
    artist_id = f"ar-{cocteau}"
    info = call(client, "getArtistInfo2", id=artist_id)["artistInfo2"]
    assert info["biography"] == "From Grangemouth."
    assert call(client, "getAlbumInfo2", id=album_id)["albumInfo"]["notes"] == "1993."
    # In XML, the texts are elements.
    response = client.get("/subsonic/rest/getArtistInfo2", params={"id": artist_id})
    info = ET.fromstring(response.content).find(f"{NS}artistInfo2")
    assert info is not None and info.findtext(f"{NS}biography") == "From Grangemouth."
    # Song objects in XML: attributes.
    response = client.get("/subsonic/rest/getAlbum", params={"id": album_id})
    xml_song = ET.fromstring(response.content).find(f"{NS}album/{NS}song")
    assert xml_song is not None
    assert xml_song.get("title") == "Evangeline" and xml_song.get("isDir") == "false"


def test_radio_notes_and_cover(client: TestClient, session: Session, settings: Any) -> None:
    [entry] = radio_episode(session, "ep://audio/song.mp3", [("A", "B", None, 0, 1000)])
    episode = entry.episode
    episode.description = "Two hours of tapes."
    session.commit()
    client.put(f"/api/notes/radio_episode/{episode.id}", json={"body": "Great."})
    notes = call(client, "getAlbumInfo2", id=f"re-{episode.id}")["albumInfo"]["notes"]
    assert notes == "Two hours of tapes.\n\nGreat."
    song = call(client, "getSong", id=f"es-{episode.id}")["song"]
    assert song["comment"] == notes and "coverArt" not in song


def test_playlists(client: TestClient, lib: dict[str, Any], session: Session) -> None:
    [entry, untimed] = radio_episode(
        session,
        "ep://audio/album.flac",
        [("Nina Simone", "Sinnerman", None, 1000, 2500), ("X", "Y", None, None, None)],
    )
    evangeline, ruth = lib["evangeline_song"]["id"], f"rc-{lib['ruth']['id']}"
    created = call(client, "createPlaylist", name="Night", songId=[evangeline, ruth])["playlist"]
    assert created["name"] == "Night" and created["songCount"] == 2
    assert [s["id"] for s in created["entry"]] == [evangeline, ruth]
    playlist_id = created["id"]
    # By POST as multipart form data too, repeated fields and all (a file is no parameter).
    response = client.post(
        "/subsonic/rest/createPlaylist.view",
        data={"f": "json", "name": "Day", "songId": [ruth, evangeline]},
        files={"songId": ("song.txt", b"rc-0")},
    )
    assert response.request.headers["content-type"].startswith("multipart/form-data")
    day = response.json()["subsonic-response"]["playlist"]
    assert day["name"] == "Day" and [s["id"] for s in day["entry"]] == [ruth, evangeline]
    call(client, "deletePlaylist", id=day["id"])

    call(
        client,
        "updatePlaylist",
        playlistId=playlist_id,
        songIndexToRemove=0,
        songIdToAdd=[f"rt-{entry.id}", evangeline],
        name="Late",
    )
    playlist = call(client, "getPlaylist", id=playlist_id)["playlist"]
    assert playlist["name"] == "Late"
    assert [s["id"] for s in playlist["entry"]] == [ruth, f"rt-{entry.id}", evangeline]
    radio = playlist["entry"][1]
    assert radio["title"] == "Sinnerman" and radio["artist"] == "Nina Simone"
    assert radio["duration"] == 1
    assert radio["suffix"] == "oga"  # a range of album.flac: cut into Ogg
    # The app sees the same playlist.
    detail = client.get(f"/api/playlists/{playlist_id.removeprefix('pl-')}").json()
    assert [i["kind"] for i in detail["items"]] == ["recording", "episode_track", "recording"]
    assert detail["items"][2]["track_id"] is not None

    # Replace the songs.
    replaced = call(client, "createPlaylist", playlistId=playlist_id, songId=[ruth])["playlist"]
    assert [s["id"] for s in replaced["entry"]] == [ruth]
    [summary] = call(client, "getPlaylists")["playlists"]["playlist"]
    assert summary["songCount"] == 1 and summary["owner"] == "me"

    # What cannot be an item: an entry without a time range, a whole episode; nor can a
    # position out of range be removed.
    for song in (f"rt-{untimed.id}", f"es-{entry.episode_id}"):
        assert fail(client, "updatePlaylist", playlistId=playlist_id, songIdToAdd=song) == 0
    assert fail(client, "updatePlaylist", playlistId=playlist_id, songIndexToRemove=5) == 0
    assert call(client, "getPlaylist", id=playlist_id)["playlist"]["songCount"] == 1

    call(client, "deletePlaylist", id=playlist_id)
    assert call(client, "getPlaylists")["playlists"] == {"playlist": []}


def test_ignored_and_empty(client: TestClient, lib: dict[str, Any]) -> None:
    song = lib["evangeline_song"]["id"]
    for method in ("star", "unstar", "setRating", "scrobble", "savePlayQueue"):
        call(client, method, id=song, rating=5)
    assert call(client, "getStarred2")["starred2"] == {}
    assert call(client, "getGenres")["genres"] == {}
    assert "playQueue" not in call(client, "getPlayQueue")
    user = call(client, "getUser", username="me")["user"]
    assert user["streamRole"] is True and user["adminRole"] is False


def test_multi_artist_album(client: TestClient, session: Session) -> None:
    """An album credited to two artists is each one's; its lead artist is its artistId."""
    a, b = make_artist(client, "Eno"), make_artist(client, "Cale")
    album = post(
        client,
        "/api/release-groups",
        {
            "title": "Wrong Way Up",
            "artist_credit": [{"artist_id": a["id"], "join_phrase": " & "}, {"artist_id": b["id"]}],
        },
    )
    song = make_recording(client, a, "Spinning Away")
    make_track(client, album, song, 1)
    post(
        client,
        "/api/sources",
        {"kind": "file", "uri": "ep://audio/song.opus", "recording_id": song["id"]},
    )
    for artist in (a, b):
        [found] = call(client, "getArtist", id=f"ar-{artist['id']}")["artist"]["album"]
        assert found["artist"] == "Eno & Cale" and found["artistId"] == f"ar-{a['id']}"
        assert [x["name"] for x in found["artists"]] == ["Eno", "Cale"]


def test_radio_only_recordings_in_playlists(
    client: TestClient, session: Session, tmp_path: Path
) -> None:
    """A recording only heard on the radio is a song only while a playlist holds it (as a
    radio entry, or itself); then it streams as a cut of the episode, and its radio-only
    album shows only that song."""
    perry = make_artist(client, "Perry Leopold")
    album = post(
        client,
        "/api/release-groups",
        {"title": "Christian Lucifer", "artist_credit": [{"artist_id": perry["id"]}]},
    )
    paranoid = make_recording(client, perry, "The Absurd Paranoid")
    other = make_recording(client, perry, "Christian Lucifer")
    make_track(client, album, paranoid, 1)
    make_track(client, album, other, 2)
    [entry, _] = radio_episode(
        session,
        "ep://audio/song.m4a",
        [
            ("Perry Leopold", "The Absurd Paranoid", uuid.UUID(paranoid["id"]), 500, 1500),
            ("Perry Leopold", "Christian Lucifer", uuid.UUID(other["id"]), 1500, None),
        ],
    )
    assert entry.source is not None and entry.source.parent is not None
    entry.source.parent.codec = "aac"  # as the probed episode file would say
    session.commit()

    def synced() -> set[str]:
        return {
            s["title"]
            for s in search(client, "", songCount=50, artistCount=0, albumCount=0)["song"]
        }

    # Radio-only: not in the library.
    assert synced() == {"Episode night"}
    artists = search(client, "", artistCount=10, albumCount=0, songCount=0)["artist"]
    assert [a["name"] for a in artists] == ["Late Night Tapes"]

    # In a playlist (through the app, as a radio entry): its track is a song.
    playlist = post(client, "/api/playlists", {"name": "intense spoken word"})
    post(client, f"/api/playlists/{playlist['id']}/items", {"episode_track_id": str(entry.id)})
    assert synced() == {"Episode night", "The Absurd Paranoid"}
    [song] = call(client, "getPlaylist", id=f"pl-{playlist['id']}")["playlist"]["entry"]
    assert song["id"].startswith("tr-") and song["title"] == "The Absurd Paranoid"
    assert (
        song["album"] == "Christian Lucifer" and song["suffix"] == "aac" and song["duration"] == 1
    )
    # Its album only has that song; its artist is in the library.
    assert call(client, "getAlbum", id=song["albumId"])["album"]["songCount"] == 1
    index = call(client, "getArtists", musicFolderId=1)["artists"]["index"]
    assert [a["name"] for i in index for a in i["artist"]] == ["Perry Leopold"]
    # It plays: the entry's slice, cut out of the episode.
    response = client.get("/subsonic/rest/stream", params={"id": song["id"]})
    assert response.status_code == 200 and response.headers["content-type"] == "audio/aac"
    assert 0.9 < _probe(response.content, tmp_path, "aac")["decoded"] < 1.2

    # Saving the playlist from a player (all its songs again, one more) keeps the radio
    # entry an entry in the app; the new song is a recording item.
    paranoid_song = call(client, "getSong", id=song["id"])["song"]["id"]
    call(
        client,
        "createPlaylist",
        playlistId=f"pl-{playlist['id']}",
        songId=[f"rc-{other['id']}", paranoid_song],
    )
    items = client.get(f"/api/playlists/{playlist['id']}").json()["items"]
    assert [(i["kind"], i["title"]) for i in items] == [
        ("recording", "Christian Lucifer"),
        ("episode_track", "The Absurd Paranoid"),
    ]
    assert items[1]["episode_track"]["track"]["id"] == str(entry.id)
    assert synced() == {"Episode night", "The Absurd Paranoid", "Christian Lucifer"}

    # Out of the playlist: out of the library again.
    call(client, "deletePlaylist", id=f"pl-{playlist['id']}")
    assert synced() == {"Episode night"}
