import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.api.deps import get_musicbrainz
from ep.main import app
from ep.models import (
    Artist,
    Note,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
)
from ep.playback import playabilities
from ep.radio import _deletable_audio, radio_only_ids
from ep.repositories import Repository, local_path
from ep.settings import Settings
from tests.fakes import MIXCLOUD_NO_TRACKLIST, NTS_EPISODE
from tests.helpers import (
    make_artist,
    make_recording,
    make_release_group,
    make_track,
    post,
    radio_episode,
)
from tests.imports import (
    ENTRIES,
    LIMBO_POSITION,
    _episode_data,
    _serve,
    count,
    episode_tracks,
    start,
)
from tests.mock_musicbrainz import (
    FLOATING_POINTS,
    HOSIANNA_MANTRA,
    MOVEMENT_1,
    PROMISES_RELEASE,
    SHINICHI_ATOBE,
    MockMusicBrainz,
)
from tests.test_query_counts import count_selects


def test_radio_only_filtering_and_playback(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    audio_dir: Path,
    settings: Settings,
) -> None:
    start(client)
    run_nts()
    names = {a["name"] for a in client.get("/api/artists").json()}
    assert {"Cocteau Twins", "Mark Kozelek", "YMO"} <= names
    assert "Nigel Peake" not in names
    everyone = {a["name"] for a in client.get("/api/artists?include_radio_only=true").json()}
    assert "Nigel Peake" in everyone
    peake = session.exec(select(Artist).where(Artist.name == "Nigel Peake")).one()
    assert client.get(f"/api/artists/{peake.id}/recordings").json() == []
    [recording] = client.get(f"/api/artists/{peake.id}/recordings?include_radio_only=true").json()
    assert recording["title"] == "NORTH SIX PARTS"
    kozelek = client.get(f"/api/artists/{library['kozelek']['id']}/recordings").json()
    assert [r["title"] for r in kozelek] == ["Ruth Marie"]
    # Search hides radio-only artists and recordings by default.
    assert not [h for h in client.get("/api/search?q=nigel peake").json() if h["type"] == "artist"]
    hits = client.get("/api/search?q=nigel peake&include_radio_only=true").json()
    assert any(h["type"] == "artist" and h["title"] == "Nigel Peake" for h in hits)
    hits = client.get("/api/search?q=north six parts").json()
    assert not [h for h in hits if h["type"] == "recording"]
    assert any(
        h["type"] == "recording"
        for h in client.get("/api/search?q=north six parts&include_radio_only=true").json()
    )

    # A radio-only recording that gets a proper file is no longer radio-only, and plays
    # the file, not the radio slice (older as it is).
    peake_id = session.exec(select(Recording.id).where(Recording.title == "NORTH SIX PARTS")).one()
    [entry] = [t for t in episode_tracks(session).values() if t.recording_id == peake_id]
    file = post(
        client,
        "/api/sources",
        {"kind": "file", "uri": "ep://audio/song.m4a", "recording_id": str(peake_id)},
    )
    peake = session.get_one(Recording, peake_id)
    playback = playabilities(session, [peake], settings)[peake_id].playback
    assert playback is not None
    assert str(playback.source_id) == file["id"] and playback.source_id != entry.source_id
    names = {a["name"] for a in client.get("/api/artists").json()}
    assert "Nigel Peake" in names
    # Evangeline: the album track plays the album file.
    rg_tracks = client.get(
        f"/api/release-groups/{_release_group_of(client, library)}/tracks"
    ).json()
    assert rg_tracks[0]["playability"]["playback"]["source_id"] == library["album_file"]["id"]


def _release_group_of(client: TestClient, library: dict[str, Any]) -> str:
    detail = client.get(f"/api/recordings/{library['evangeline']['id']}").json()
    return detail["tracks"][0]["release_group"]["id"]


def test_radio_endpoints(
    client: TestClient, session: Session, run_nts: Any, library: dict[str, Any], settings: Settings
) -> None:
    start(client)
    run_nts()
    [show] = client.get("/api/radio/shows").json()
    assert show["name"] == "The Early Bird Show w/ PAM"
    assert show["image_url"].startswith(f"/api/covers/radio-show/{show['id']}?v=")
    assert client.get(show["image_url"]).headers["content-type"] == "image/png"
    assert client.get(f"/api/radio/shows/{show['id']}").json() == {**show, "episode_count": 1}
    [episode] = client.get(f"/api/radio/shows/{show['id']}/episodes").json()
    assert episode["url"] == NTS_EPISODE and episode["location"] == "Paris"
    assert client.get(episode["image_url"]).status_code == 200

    detail = client.get(f"/api/radio/episodes/{episode['id']}").json()
    assert detail["show"]["id"] == show["id"]
    assert detail["playback"]["file_source_id"] == episode["source_id"]
    assert detail["playback"]["start_ms"] == 0
    tracks = detail["tracks"]
    assert [t["position"] for t in tracks] == list(range(1, ENTRIES + 1))
    first = tracks[0]
    assert (first["start_ms"], first["end_ms"], first["offset_is_estimate"]) == (8000, 430000, True)
    assert first["playback"]["file_source_id"] == episode["source_id"]
    assert (first["playback"]["start_ms"], first["playback"]["end_ms"]) == (8000, 430000)
    assert first["in_library"] is False and first["library_playback"] is None
    assert first["recording"]["artist_credit"]["name"] == "Nigel Peake"
    ruth = tracks[4]
    assert ruth["recording"]["id"] == library["ruth"]["id"]
    assert ruth["in_library"] is True and ruth["library_playback"]["file_source_id"]
    assert tracks[LIMBO_POSITION - 1]["recording"] is None
    # The slice streams the episode file.
    stream = client.get(f"/api/sources/{first['source_id']}/stream", headers={"Range": "bytes=0-9"})
    assert stream.status_code == 206

    # Appearances.
    [appearance] = client.get(f"/api/recordings/{library['ruth']['id']}/radio-appearances").json()
    assert appearance["episode"]["id"] == episode["id"]
    assert appearance["show"]["id"] == show["id"]
    assert (appearance["position"], appearance["start_ms"]) == (5, 1044000)
    by_artist = client.get(f"/api/artists/{library['kozelek']['id']}/radio-appearances").json()
    assert [a["episode_track_id"] for a in by_artist] == [appearance["episode_track_id"]]
    assert client.get(f"/api/recordings/{uuid.uuid4()}/radio-appearances").status_code == 404

    # Search and resolve.
    hits = client.get("/api/search?q=early bird&types=radio_show&types=radio_episode").json()
    assert {(h["type"], h["id"]) for h in hits} == {
        ("radio_show", show["id"]),
        ("radio_episode", episode["id"]),
    }
    episode_hit = next(h for h in hits if h["type"] == "radio_episode")
    assert (episode_hit["subtitle"], episode_hit["date"]) == (
        "The Early Bird Show w/ PAM",
        "2026-11-12",
    )
    assert episode_hit["cover_url"] == episode["image_url"] and episode_hit["mbid"] is None
    for type, id in ("radio_show", show["id"]), ("radio_episode", episode["id"]):
        assert client.get(f"/api/resolve/{type}/{id}").json() == {"type": type, "id": id}

    # Edits.
    response = client.patch(f"/api/radio/shows/{show['id']}", json={"description": "Dawn chorus"})
    assert response.json()["description"] == "Dawn chorus"
    response = client.patch(
        f"/api/radio/episodes/{episode['id']}", json={"location": None, "name": "PAM & Alice"}
    )
    assert (response.json()["location"], response.json()["name"]) == (None, "PAM & Alice")

    # Deleting the episode removes what only it knew; library recordings stay.
    recordings, artists = count(session, Recording), count(session, Artist)
    audio = local_path(session.get_one(Source, uuid.UUID(episode["source_id"])).uri or "", settings)
    response = client.delete(f"/api/radio/episodes/{episode['id']}?delete_audio=true")
    assert response.status_code == 204, response.text
    session.expire_all()
    assert count(session, RadioEpisodeTrack) == 0
    # (and "Doris", a track of The Route now)
    assert count(session, Recording) == recordings - (ENTRIES - 4)
    assert count(session, Artist) < artists
    for kept in (library["evangeline"], library["ruth"], *library["limbos"]):
        assert session.get(Recording, uuid.UUID(kept["id"])) is not None
    assert session.exec(select(Artist).where(Artist.name == "Nigel Peake")).first() is None
    kinds = set(session.exec(select(Source.kind)).all())
    assert SourceKind.slice not in kinds and SourceKind.nts not in kinds
    assert SourceKind.soundcloud not in kinds
    assert not audio.exists()
    assert list((settings.library_dir / "_covers" / "radio-episode").iterdir()) == []
    assert client.delete(f"/api/radio/shows/{show['id']}").status_code == 204
    assert count(session, RadioShow) == 0


def test_radio_list_query_counts(
    client: TestClient, session: Session, run_nts: Any, library: dict[str, Any]
) -> None:
    start(client)
    run_nts()
    show = session.exec(select(RadioShow)).one()
    episode = session.exec(select(RadioEpisode)).one()
    for path, expected in [
        # Paged lists: one more for the total.
        ("/api/radio/shows", 2),
        (f"/api/radio/shows/{show.id}/episodes", 3),
        # episode + show, tracks + recordings + credits, credit names, sources + ancestors,
        # the recordings' albums (covers), the files of those on none (their covers)
        (f"/api/radio/episodes/{episode.id}", 6),
        # recording, entries + episodes + shows + recording credits + slices, names,
        # slices + ancestors
        (f"/api/recordings/{library['ruth']['id']}/radio-appearances", 4),
        (f"/api/artists/{library['kozelek']['id']}/radio-appearances", 4),
        ("/api/artists", 2),
        # artist, total, recordings + credits, names, sources + ancestors, albums
        # (covers), the files of those on none (their covers)
        (f"/api/artists/{library['kozelek']['id']}/recordings", 7),
    ]:
        with count_selects(session) as statements:
            response = client.get(path)
        assert response.status_code == 200, response.text
        assert len(statements) == expected, (path, "\n\n".join(statements))


def test_delete_audio_only_deletes_library_files(tmp_path: Path) -> None:
    library = tmp_path / "library"
    watched = tmp_path / "watch"
    (library / "_radio").mkdir(parents=True)
    watched.mkdir()
    inside = library / "_radio" / "episode.opus"
    outside = watched / "episode.opus"
    for path in inside, outside:
        path.write_bytes(b"audio")
    (library / "link.opus").symlink_to(outside)
    (library / "watch").symlink_to(watched, target_is_directory=True)
    settings = Settings(
        repositories={
            "library": Repository(path=library, managed=True),
            "watch": Repository(path=watched, watched=True),
        }
    )

    def deletable(uri: str, managed: bool = True) -> Path | None:
        source = Source(kind=SourceKind.file, uri=uri, managed=managed)
        return _deletable_audio(source, settings)

    assert deletable("ep://library/_radio/episode.opus") == inside.resolve()
    assert deletable("ep://library/_radio/episode.opus", managed=False) is None
    assert deletable("ep://library/../watch/episode.opus") is None
    assert deletable("ep://watch/episode.opus") is None  # not the managed repository
    assert deletable("ep://library/link.opus") is None
    assert deletable("ep://library/watch/episode.opus") is None
    assert deletable(str(inside)) is None  # a path, not a URI
    assert deletable("ep://library/_radio/missing.opus") is None
    assert inside.exists() and outside.exists()


# Tags and notes


def entity_tags(client: TestClient, type: str, id: object) -> list[str]:
    response = client.get(f"/api/entity-tags/{type}/{id}")
    assert response.status_code == 200, response.text
    return [tag["name"] for tag in response.json()]


def test_annotated_radio_recordings_are_kept(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """Deleting an episode, re-importing it or re-pointing an entry deletes the
    recordings only radio knew, but never one with a note, a tag or a link to it (the
    user's writing is never deleted as a side effect); the episode's own note goes."""
    start(client)
    run_nts()
    tracks = episode_tracks(session)
    radio_only = radio_only_ids(
        session, (t.recording_id for t in tracks.values() if t.recording_id)
    )
    positions = [p for p in sorted(tracks) if tracks[p].recording_id in radio_only][:5]
    assert positions[0] == 1
    made = {p: session.get_one(Recording, tracks[p].recording_id) for p in positions}
    noted, tagged, linked, repointed, plain = made.values()
    noted_artist = noted.artist_credit.names[0].artist
    put = {"base_updated_at": None}
    assert (
        client.put(f"/api/notes/recording/{noted.id}", json={**put, "body": "!"}).status_code == 200
    )
    assert (
        client.post(f"/api/entity-tags/recording/{tagged.id}", json={"name": "x"}).status_code
        == 200
    )
    author = library["kozelek"]["id"]
    episode = session.exec(select(RadioEpisode)).one()
    body = f"[[recording:{linked.id}|this]] on [[radio_episode:{episode.id}|the show]]"
    assert client.put(f"/api/notes/artist/{author}", json={**put, "body": body}).status_code == 200
    put_note = client.put(f"/api/notes/recording/{repointed.id}", json={**put, "body": "keep"})
    assert put_note.status_code == 200
    episode_note = client.put(f"/api/notes/radio_episode/{episode.id}", json={**put, "body": "ep"})
    assert episode_note.status_code == 200

    # Re-pointing the entry away from an annotated recording keeps it.
    response = client.patch(
        f"/api/radio/episode-tracks/{tracks[positions[3]].id}",
        json={"recording_id": library["ruth"]["id"]},
    )
    assert response.status_code == 200, response.text
    session.expire_all()
    assert session.get(Recording, repointed.id) is not None

    # NTS drops the first entry from the tracklist: its recording has a note, it stays.
    data = _episode_data()
    del data["embeds"]["tracklist"]["results"][0]
    _serve(responses, data)
    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    assert session.get(Recording, noted.id) is not None

    kept = [recording.id for recording in (noted, tagged, linked, repointed)]
    plain_id = plain.id
    assert client.delete(f"/api/radio/episodes/{episode.id}").status_code == 204
    session.expire_all()
    assert all(session.get(Recording, id) is not None for id in kept)
    assert session.get(Recording, plain_id) is None
    assert session.get(Artist, noted_artist.id) is not None
    # Kept recordings are in no tracklist: no longer hidden as radio-only.
    assert radio_only_ids(session, kept) == set()
    # The episode's note went; the link to it is broken, the text stays.
    assert client.get(f"/api/notes/recording/{kept[0]}").json()["body"] == "!"
    note = client.get(f"/api/notes/artist/{author}").json()
    assert note["body"] == body
    assert [link["target"] is None for link in note["links"]] == [False, True]
    assert session.exec(select(Note).where(Note.entity_type == "radio_episode")).all() == []


def test_annotated_artist_of_a_deleted_radio_recording_is_kept(
    client: TestClient, session: Session, run_nts: Any, library: dict[str, Any]
) -> None:
    start(client)
    run_nts()
    entry = episode_tracks(session)[1]
    recording = session.get_one(Recording, entry.recording_id)
    artist = recording.artist_credit.names[0].artist
    response = client.post(f"/api/entity-tags/artist/{artist.id}", json={"name": "favourite"})
    assert response.status_code == 200
    response = client.patch(
        f"/api/radio/episode-tracks/{entry.id}", json={"recording_id": library["ruth"]["id"]}
    )
    assert response.status_code == 200
    session.expire_all()
    assert session.get(Recording, recording.id) is None
    assert session.get(Artist, artist.id) is not None
    assert entity_tags(client, "artist", artist.id) == ["favourite"]


def test_episode_track_cover_is_of_the_oldest_album_with_one(
    client: TestClient, session: Session
) -> None:
    png = (Path(__file__).parent / "fixtures" / "cover.png").read_bytes()
    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 16
    nina = make_artist(client)
    song = make_recording(client, nina)
    bare = make_recording(client, nina, "Lilac Wine")
    # The song is on the oldest album (no cover), an older and a newer one with covers.
    oldest = make_release_group(client, nina, "Oldest", date="1960")
    older = make_release_group(client, nina, "Older", date="1965-06")
    newer = make_release_group(client, nina, "Newer", date="2001")
    no_cover = make_release_group(client, nina, "No cover", date="1950")
    for album in oldest, older, newer:
        make_track(client, album, song)
    make_track(client, no_cover, bare)
    covers = {}
    for album, image, media_type in (older, png, "image/png"), (newer, jpeg, "image/jpeg"):
        url = f"/api/covers/release-group/{album['id']}"
        response = client.put(url, content=image, headers={"Content-Type": media_type})
        covers[album["id"]] = response.json()["cover_url"]
    [matched, without, unmatched] = radio_episode(
        session,
        "ep://audio/episode.mp3",
        [
            ("Nina Simone", "Sinnerman", uuid.UUID(song["id"]), 0, 1000),
            ("Nina Simone", "Lilac Wine", uuid.UUID(bare["id"]), 1000, 2000),
            ("Somebody", "Untitled", None, 2000, None),
        ],
    )

    tracks = client.get(f"/api/radio/episodes/{matched.episode_id}").json()["tracks"]
    assert [t["cover_url"] for t in tracks] == [covers[older["id"]], None, None]
    # Matching the track to the song gives it the cover (the PATCH response too).
    response = client.patch(
        f"/api/radio/episode-tracks/{unmatched.id}", json={"recording_id": song["id"]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["cover_url"] == covers[older["id"]]
    response = client.patch(f"/api/radio/episode-tracks/{without.id}", json={"recording_id": None})
    assert response.json()["cover_url"] is None

    playlist = post(client, "/api/playlists", {"name": "Night"})
    response = client.post(
        f"/api/playlists/{playlist['id']}/items", json={"episode_track_id": str(matched.id)}
    )
    [item] = response.json()["items"]
    assert item["episode_track"]["track"]["cover_url"] == covers[older["id"]]
    detail = client.get(f"/api/playlists/{playlist['id']}").json()
    assert detail["items"][0]["episode_track"]["track"]["cover_url"] == covers[older["id"]]


# Tracklist entries written by hand (``ep.radio_entries``)


@pytest.fixture
def mb(client: TestClient) -> Iterator[MockMusicBrainz]:
    """The API's MusicBrainz client."""
    mock = MockMusicBrainz()
    app.dependency_overrides[get_musicbrainz] = lambda: mock
    yield mock
    del app.dependency_overrides[get_musicbrainz]


def _add(client: TestClient, episode_id: object, **body: Any) -> dict[str, Any]:
    response = client.post(f"/api/radio/episodes/{episode_id}/tracks", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _tracklist(client: TestClient, episode_id: object) -> list[tuple[int, str, bool]]:
    tracks = client.get(f"/api/radio/episodes/{episode_id}").json()["tracks"]
    return [(t["position"], t["title_text"], t["added_by_hand"]) for t in tracks]


def test_tracklist_written_by_hand(
    client: TestClient, session: Session, mb: MockMusicBrainz, library: dict[str, Any]
) -> None:
    station, _ = radio_episode(
        session,
        "ep://audio/episode.mp3",
        [
            ("Nina Simone", "Sinnerman", None, 0, 60_000),
            ("Somebody", "Untitled", None, 60_000, None),
        ],
    )
    episode = station.episode
    assert episode.source is not None
    episode.source.duration_ms = 600_000
    session.commit()
    eid = episode.id

    # Unmatched, last, with a slice of the episode file.
    talk = _add(client, eid, artist_text="DJ", title_text="Talk", start_ms=120_000, end_ms=180_000)
    assert (talk["position"], talk["recording"], talk["added_by_hand"]) == (3, None, True)
    assert (talk["start_ms"], talk["end_ms"], talk["musicbrainz_lookup"]) == (
        120_000,
        180_000,
        None,
    )
    piece = session.get_one(Source, uuid.UUID(talk["source_id"]))
    assert piece.kind is SourceKind.slice and piece.parent_id == episode.source_id
    # A library recording, inserted first: the others move down.
    ruth = _add(
        client,
        eid,
        artist_text="Mark Kozelek",
        title_text="Ruth Marie",
        position=1,
        recording_id=library["ruth"]["id"],
        start_ms=0,
        offset_is_estimate=True,
    )
    assert ruth["recording"]["id"] == library["ruth"]["id"] and ruth["end_ms"] is None
    assert ruth["offset_is_estimate"] and ruth["musicbrainz_lookup"] == "accepted"
    assert _tracklist(client, eid) == [
        (1, "Ruth Marie", True),
        (2, "Sinnerman", False),
        (3, "Untitled", False),
        (4, "Talk", True),
    ]

    # A MusicBrainz recording on a given release: the release is added (radio-only),
    # nothing is searched.
    movement = _add(
        client,
        eid,
        artist_text="Floating Points",
        title_text="Movement 1",
        recording_mbid=MOVEMENT_1,
        release_mbid=PROMISES_RELEASE,
        start_ms=200_000,
    )
    assert movement["recording"]["mbid"] == MOVEMENT_1 and movement["position"] == 5
    assert movement["musicbrainz_lookup"] == "accepted"
    assert "Promises" in movement["musicbrainz_lookup_detail"]
    group = session.exec(
        select(ReleaseGroup).where(ReleaseGroup.release_mbid == uuid.UUID(PROMISES_RELEASE))
    ).one()
    assert len(group.tracks) == 9
    # Only a recording MBID: a standalone recording.
    mantra = _add(
        client, eid, artist_text="Popol Vuh", title_text="Hosianna", recording_mbid=HOSIANNA_MANTRA
    )
    assert mantra["recording"]["mbid"] == HOSIANNA_MANTRA and mantra["start_ms"] is None
    recording = session.get_one(Recording, uuid.UUID(mantra["recording"]["id"]))
    assert recording.tracks == []
    # Only the artists: a radio-only recording without MBID (Shinichi Atobe imported by
    # MBID, Floating Points the library's), reused for the same title and credit.
    artists = [{"mbid": FLOATING_POINTS, "join_phrase": " & "}, {"mbid": SHINICHI_ATOBE}]
    dub = _add(
        client, eid, artist_text="FP & Atobe", title_text="Unreleased Dub", artist_mbids=artists
    )
    again = _add(client, eid, artist_text="?", title_text="unreleased dub!", artist_mbids=artists)
    assert dub["recording"]["id"] == again["recording"]["id"]
    assert dub["recording"]["mbid"] is None and dub["recording"]["title"] == "Unreleased Dub"
    assert dub["recording"]["artist_credit"]["name"] == "Floating Points & Shinichi Atobe"
    assert dub["state"] == "excerpt_only" and dub["musicbrainz_lookup"] == "accepted"
    dub_id = uuid.UUID(dub["recording"]["id"])
    assert radio_only_ids(session, [dub_id]) == {dub_id}
    assert not [r for r in mb.requests if "query" in r.url.params]  # never searched

    # Errors change nothing.
    count_before = count(session, RadioEpisodeTrack)
    url = f"/api/radio/episodes/{eid}/tracks"
    text = {"artist_text": "A", "title_text": "B"}
    for body, field in [
        ({**text, "start_ms": 600_000}, "start_ms"),
        ({**text, "start_ms": 0, "end_ms": 600_001}, "end_ms"),
        ({**text, "start_ms": 10, "end_ms": 10}, "end_ms"),
        ({**text, "end_ms": 10}, "start_ms"),
        (
            {**text, "recording_mbid": HOSIANNA_MANTRA, "release_mbid": PROMISES_RELEASE},
            "recording_mbid",
        ),
        ({**text, "recording_mbid": MOVEMENT_1, "release_mbid": str(uuid.uuid4())}, "release_mbid"),
        ({**text, "artist_mbids": [{"mbid": str(uuid.uuid4())}]}, "artist_mbids"),
        ({**text, "recording_id": str(uuid.uuid4())}, "recording_id"),
    ]:
        response = client.post(url, json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json()["detail"][0]["loc"] == ["body", field], response.text
    both = {**text, "recording_id": library["ruth"]["id"], "recording_mbid": MOVEMENT_1}
    assert client.post(url, json=both).status_code == 422
    assert client.post(url, json={**text, "release_mbid": PROMISES_RELEASE}).status_code == 422
    assert client.post(f"/api/radio/episodes/{uuid.uuid4()}/tracks", json=text).status_code == 404
    session.expire_all()
    assert count(session, RadioEpisodeTrack) == count_before

    # Edits: text, position, match (a station entry too), range.
    sinnerman = _tracklist(client, eid)[1]
    assert sinnerman == (2, "Sinnerman", False)
    response = client.patch(
        f"/api/radio/episode-tracks/{station.id}",
        json={"title_text": "Sinner Man", "position": 4, "recording_mbid": HOSIANNA_MANTRA},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["title_text"], body["position"]) == ("Sinner Man", 4)
    assert body["recording"]["id"] == mantra["recording"]["id"]
    assert body["musicbrainz_lookup"] == "accepted" and not body["added_by_hand"]
    assert [p for p, *_ in _tracklist(client, eid)] == list(range(1, 9))
    assert [t for _, t, _ in _tracklist(client, eid)][:5] == [
        "Ruth Marie",
        "Untitled",
        "Talk",
        "Sinner Man",
        "Movement 1",
    ]
    response = client.patch(
        f"/api/radio/episode-tracks/{talk['id']}",
        json={
            "title_text": "Unreleased  Dub",
            "artist_mbids": artists,
            "start_ms": 130_000,
            "position": 99,
        },
    )
    body = response.json()
    assert body["recording"]["id"] == dub["recording"]["id"] and body["position"] == 8
    assert (body["start_ms"], body["end_ms"]) == (130_000, 180_000)
    response = client.patch(f"/api/radio/episode-tracks/{talk['id']}", json={"end_ms": 700_000})
    assert response.status_code == 422
    # Un-matched by hand: imports match it again.
    response = client.patch(f"/api/radio/episode-tracks/{station.id}", json={"recording_id": None})
    assert response.json()["musicbrainz_lookup"] is None

    # Deleting: the slice goes, the radio-only recording once no entry plays it; the
    # later entries move up.
    titles = [t for _, t, _ in _tracklist(client, eid)]
    for entry in again, talk, dub:
        piece_id = session.get_one(RadioEpisodeTrack, uuid.UUID(entry["id"])).source_id
        assert client.delete(f"/api/radio/episode-tracks/{entry['id']}").status_code == 204
        session.expire_all()
        assert piece_id is None or session.get(Source, piece_id) is None
        remaining = session.get(Recording, dub_id) is not None
        assert remaining == (entry is not dub)
    titles.remove("unreleased dub!")
    titles.remove("Unreleased  Dub")
    titles.remove("Unreleased Dub")
    assert _tracklist(client, eid) == [
        (i, t, h) for i, (_, t, h) in enumerate(_tracklist(client, eid), 1)
    ]
    assert [t for _, t, _ in _tracklist(client, eid)] == titles
    assert client.delete(f"/api/radio/episode-tracks/{talk['id']}").status_code == 404


def test_reimport_keeps_entries_written_by_hand(
    client: TestClient,
    session: Session,
    run_nts: Any,
    run_mixcloud: Any,
    library: dict[str, Any],
    mb: MockMusicBrainz,
) -> None:
    # NTS: an entry added after the first station entry stays there, untouched.
    start(client)
    run_nts()
    episode = session.exec(select(RadioEpisode)).one()
    before = {p: (t.recording_id, t.source_id) for p, t in episode_tracks(session).items()}
    hand = _add(
        client,
        episode.id,
        artist_text="Me",
        title_text="Intro",
        position=2,
        recording_id=library["ruth"]["id"],
    )
    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    tracks = episode_tracks(session)
    assert len(tracks) == ENTRIES + 1
    assert str(tracks[2].id) == hand["id"] and tracks[2].added_by_hand
    assert str(tracks[2].recording_id) == library["ruth"]["id"]
    station = {p - (p > 2): (t.recording_id, t.source_id) for p, t in tracks.items() if p != 2}
    assert station == before

    # Mixcloud without a tracklist: the hand-written one stays as it is.
    job = client.post("/api/imports", json={"kind": "mixcloud", "input": MIXCLOUD_NO_TRACKLIST})
    run_mixcloud()
    cloudcast = session.exec(
        select(RadioEpisode).where(RadioEpisode.url == MIXCLOUD_NO_TRACKLIST)
    ).one()
    first = _add(client, cloudcast.id, artist_text="Jameszoo", title_text="Flowers", start_ms=0)
    second = _add(
        client,
        cloudcast.id,
        artist_text="Skee Mask",
        title_text="Dub",
        artist_mbids=[{"mbid": SHINICHI_ATOBE}],
        start_ms=500,
    )
    expected = _tracklist(client, cloudcast.id)
    assert expected == [(1, "Flowers", True), (2, "Dub", True)]
    client.post(f"/api/imports/{job.json()['id']}/retry")
    run_mixcloud()
    session.expire_all()
    assert _tracklist(client, cloudcast.id) == expected
    detail = client.get(f"/api/radio/episodes/{cloudcast.id}").json()["tracks"]
    assert [t["id"] for t in detail] == [first["id"], second["id"]]
    assert detail[1]["recording"]["id"] == second["recording"]["id"]
    assert detail[0]["source_id"] == first["source_id"]
