import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.helpers import (
    TIMESTAMP,
    credit,
    make_artist,
    make_episode_track,
    make_recording,
    make_release_group,
    make_source,
    make_track,
    post,
)


def test_create_and_get_artist(client: TestClient) -> None:
    mbid = str(uuid.uuid4())
    artist = make_artist(client, "  Nina Simone ", mbid=mbid, type="person")
    assert artist["name"] == "Nina Simone"
    assert artist["sort_name"] == "Nina Simone"  # defaults to the name
    assert artist["disambiguation"] == ""
    assert artist["mbid"] == mbid
    assert artist["type"] == "person"
    assert artist["original_name"] is None

    response = client.get(f"/api/artists/{artist['id']}")
    assert response.status_code == 200
    assert response.json() == {
        **artist,
        "counts": {
            "release_groups": 0,
            "radio_only_release_groups": 0,
            "loose_recordings": 0,
            "radio_only_loose_recordings": 0,
            "appearances": 0,
            "radio_only_appearances": 0,
            "radio_episodes": 0,
        },
        "radio_only": False,
    }
    assert artist["link"] == f"[[artist:{mbid}|Nina Simone]]"


def test_original_name(client: TestClient) -> None:
    """Set, changed and cleared like the other fields; a PATCH without it keeps it."""
    artist = make_artist(client, "Shinichi Atobe", original_name="跡部進一")
    assert artist["original_name"] == "跡部進一"
    url = f"/api/artists/{artist['id']}"
    assert client.patch(url, json={"name": "Atobe"}).json()["original_name"] == "跡部進一"
    assert client.patch(url, json={"original_name": " "}).status_code == 422
    assert client.patch(url, json={"original_name": None}).json()["original_name"] is None


def test_create_artist_validation(client: TestClient) -> None:
    assert client.post("/api/artists", json={"name": " "}).status_code == 422
    assert client.post("/api/artists", json={"name": "X", "type": "robot"}).status_code == 422


def test_duplicate_mbid_conflicts(client: TestClient) -> None:
    mbid = str(uuid.uuid4())
    make_artist(client, "A", mbid=mbid)
    response = client.post("/api/artists", json={"name": "B", "mbid": mbid})
    assert response.status_code == 409
    assert "uq_artist_mbid" in response.json()["detail"]
    # The session is still usable after the conflict.
    make_artist(client, "C")


def test_get_missing_artist(client: TestClient) -> None:
    assert client.get(f"/api/artists/{uuid.uuid4()}").status_code == 404


def test_list_artists_by_sort_name_with_pagination(client: TestClient) -> None:
    make_artist(client, "The Beatles", sort_name="Beatles, The")
    make_artist(client, "Can")
    make_artist(client, "ABBA")
    names = [a["name"] for a in client.get("/api/artists").json()]
    assert names == ["ABBA", "The Beatles", "Can"]
    response = client.get("/api/artists", params={"limit": 1, "offset": 1})
    assert [a["name"] for a in response.json()] == ["The Beatles"]
    assert response.headers["X-Total-Count"] == "3"
    assert client.get("/api/artists", params={"q": "b"}).headers["X-Total-Count"] == "2"
    assert client.get("/api/artists", params={"limit": 0}).status_code == 422


def test_artist_position_in_the_list(client: TestClient) -> None:
    abba = make_artist(client, "ABBA")
    beatles = make_artist(client, "The Beatles", sort_name="Beatles, The")
    bjork = make_artist(client, "Björk")
    can = make_artist(client, "Can")

    def position(**params: str) -> dict:
        response = client.get("/api/artists/position", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    # Type-to-select: the first artist at or after the text, ignoring case and accents.
    assert position(sort_name="bjo") == {"offset": 2, "id": bjork["id"]}
    assert position(sort_name="B") == {"offset": 1, "id": beatles["id"]}
    assert position(sort_name="zz") == {"offset": 4, "id": None}
    # Navigate-to: where an artist is, in the list with the same filter.
    assert position(id=can["id"]) == {"offset": 3, "id": can["id"]}
    assert position(id=can["id"], q="c") == {"offset": 0, "id": can["id"]}
    assert position(sort_name="bk", q="a") == {"offset": 2, "id": can["id"]}  # no Björk
    response = client.get("/api/artists/position", params={"id": bjork["id"], "q": "c"})
    assert response.status_code == 404  # filtered out
    assert client.get("/api/artists/position").status_code == 422
    both = {"id": abba["id"], "sort_name": "a"}
    assert client.get("/api/artists/position", params=both).status_code == 422


def test_update_artist(client: TestClient) -> None:
    artist = make_artist(client, "Prince", mbid=str(uuid.uuid4()), type="person")
    response = client.patch(
        f"/api/artists/{artist['id']}", json={"disambiguation": "US singer", "mbid": None}
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["disambiguation"] == "US singer"
    assert updated["mbid"] is None
    assert updated["name"] == "Prince"  # omitted fields are left alone
    assert updated["type"] == "person"
    assert updated["updated_at"] > artist["updated_at"]


def test_update_artist_rejects_null_for_required_field(client: TestClient) -> None:
    artist = make_artist(client)
    assert client.patch(f"/api/artists/{artist['id']}", json={"name": None}).status_code == 422
    assert client.patch(f"/api/artists/{uuid.uuid4()}", json={}).status_code == 404


def test_delete_artist(client: TestClient) -> None:
    artist = make_artist(client)
    post(client, f"/api/artists/{artist['id']}/external-ids", {"scheme": "spotify", "value": "x"})
    assert client.delete(f"/api/artists/{artist['id']}").status_code == 204
    assert client.get(f"/api/artists/{artist['id']}").status_code == 404
    assert client.delete(f"/api/artists/{artist['id']}").status_code == 404


def test_delete_credited_artist_conflicts(client: TestClient) -> None:
    artist = make_artist(client)
    recording = make_recording(client, artist)
    assert client.delete(f"/api/artists/{artist['id']}").status_code == 409
    # Once nothing uses the credit any more, the artist can go.
    assert client.delete(f"/api/recordings/{recording['id']}").status_code == 204
    assert client.delete(f"/api/artists/{artist['id']}").status_code == 204


def test_list_artist_release_groups(client: TestClient) -> None:
    nina = make_artist(client, "Nina Simone")
    other = make_artist(client, "Someone Else")
    make_release_group(client, nina, "Undated")
    make_release_group(client, nina, "Pastel Blues", date="1965-10")
    make_release_group(client, nina, "Little Girl Blue", date="1959")
    post(
        client,
        "/api/release-groups",
        {"title": "Duets", "artist_credit": credit(other, nina), "date": "1970"},
    )
    make_release_group(client, other, "Not Nina's")

    response = client.get(f"/api/artists/{nina['id']}/release-groups")
    assert response.status_code == 200
    titles = [rg["title"] for rg in response.json()]
    assert titles == ["Little Girl Blue", "Pastel Blues", "Duets", "Undated"]
    page = client.get(f"/api/artists/{nina['id']}/release-groups", params={"limit": 2, "offset": 1})
    assert [rg["title"] for rg in page.json()] == ["Pastel Blues", "Duets"]
    assert client.get(f"/api/artists/{uuid.uuid4()}/release-groups").status_code == 404


def test_list_artist_recordings(client: TestClient) -> None:
    nina = make_artist(client, "Nina Simone")
    other = make_artist(client, "Someone Else")
    release_group = make_release_group(client, nina)
    on_album = make_recording(client, nina, "Sinnerman")
    post(
        client,
        "/api/tracks",
        {"release_group_id": release_group["id"], "recording_id": on_album["id"], "position": 1},
    )
    make_recording(client, nina, "Loose Track")
    post(client, "/api/recordings", {"title": "Duet", "artist_credit": credit(other, nina)})
    make_recording(client, other, "Not Nina's")

    def titles(**params: int) -> list[str]:
        response = client.get(f"/api/artists/{nina['id']}/recordings", params=params)
        assert response.status_code == 200, response.text
        return [recording["title"] for recording in response.json()]

    assert titles() == ["Duet", "Loose Track", "Sinnerman"]
    assert titles(standalone=True) == ["Duet", "Loose Track"]
    assert titles(standalone=False) == ["Sinnerman"]
    assert titles(standalone=True, limit=1, offset=1) == ["Loose Track"]
    assert client.get(f"/api/artists/{uuid.uuid4()}/recordings").status_code == 404


def test_list_artist_appearances(client: TestClient) -> None:
    bonobo = make_artist(client, "Bonobo")
    rhye = make_artist(client, "Rhye")
    migration = make_release_group(client, bonobo, "Migration", date="2017")
    black_sands = make_release_group(client, bonobo, "Black Sands", date="2010")
    woman = make_release_group(client, rhye, "Woman", date="2013")
    featured = post(
        client, "/api/recordings", {"title": "Break Apart", "artist_credit": credit(bonobo, rhye)}
    )
    make_track(client, migration, featured, 1)
    make_track(
        client,
        migration,
        post(client, "/api/recordings", {"title": "Second", "artist_credit": credit(bonobo, rhye)}),
        2,
    )
    make_track(client, black_sands, make_recording(client, bonobo, "Kiara"))
    make_track(client, woman, featured)  # Rhye's own album: not an appearance

    def titles(artist: dict) -> list[str]:
        response = client.get(f"/api/artists/{artist['id']}/appearances")
        assert response.status_code == 200, response.text
        return [rg["title"] for rg in response.json()]

    assert titles(rhye) == ["Migration"]
    assert titles(bonobo) == ["Woman"]
    rhye_counts = client.get(f"/api/artists/{rhye['id']}").json()["counts"]
    assert rhye_counts["appearances"] == 1
    assert rhye_counts["release_groups"] == 1
    assert client.get(f"/api/artists/{uuid.uuid4()}/appearances").status_code == 404


def test_list_artists_leaves_out_artists_that_only_appear(client: TestClient) -> None:
    """An artist only featured on others' albums is not in the list (nor has a position
    in it); one with an album or a recording of its own is, and so is one without any."""
    bonobo = make_artist(client, "Bonobo")
    rhye = make_artist(client, "Rhye")
    loose = make_artist(client, "Loose")
    make_artist(client, "Empty")
    migration = make_release_group(client, bonobo, "Migration")
    featured = post(
        client, "/api/recordings", {"title": "Break Apart", "artist_credit": credit(bonobo, rhye)}
    )
    make_track(client, migration, featured, 1)
    duet = post(
        client, "/api/recordings", {"title": "Duet", "artist_credit": credit(bonobo, loose)}
    )
    make_track(client, migration, duet, 2)
    make_recording(client, loose, "Single")  # a track of its own, on no album

    def names(**params: str) -> list[str]:
        response = client.get("/api/artists", params=params)
        assert response.status_code == 200, response.text
        return [artist["name"] for artist in response.json()]

    assert names() == ["Bonobo", "Empty", "Loose"]
    assert names(q="rhye") == []
    position = client.get("/api/artists/position", params={"id": rhye["id"]})
    assert position.status_code == 404
    assert client.get(f"/api/artists/{rhye['id']}").status_code == 200  # still has a page

    make_release_group(client, rhye, "Woman")
    assert names() == ["Bonobo", "Empty", "Loose", "Rhye"]


def test_artist_detail_filter_and_server_counts(
    client: TestClient, session: Session, audio_dir: Path
) -> None:
    bjork = make_artist(client, "Björk")
    make_artist(client, "Brant Bjork")
    make_artist(client, "Nina Simone")
    make_release_group(client, bjork, "Homogenic")
    make_recording(client, bjork, "Loose One")
    radio = make_artist(client, "Laurel Halo")
    heard = make_recording(client, radio, "Heard")
    episode_track = make_episode_track(
        session, make_source(client, "file", uri=str(audio_dir / "song.m4a")), heard["id"], 0
    )
    detail = client.get(f"/api/artists/{bjork['id']}").json()
    assert detail["counts"] == {
        "release_groups": 1,
        "radio_only_release_groups": 0,
        "loose_recordings": 1,
        "radio_only_loose_recordings": 0,
        "appearances": 0,
        "radio_only_appearances": 0,
        "radio_episodes": 0,
    }
    radio_detail = client.get(f"/api/artists/{radio['id']}").json()
    assert radio_detail["radio_only"] is True
    assert radio_detail["counts"]["radio_episodes"] == 1
    assert radio_detail["counts"]["loose_recordings"] == 0  # radio-only ones are apart
    assert radio_detail["counts"]["radio_only_loose_recordings"] == 1

    names = [a["name"] for a in client.get("/api/artists", params={"q": "BJORK"}).json()]
    assert names == ["Björk", "Brant Bjork"]
    assert client.get("/api/artists", params={"q": "laurel"}).json() == []
    assert len(
        client.get("/api/artists", params={"q": "laurel", "include_radio_only": True}).json()
    )

    server = client.get("/api/server").json()
    assert server["version"]
    assert server["counts"] == {
        "artists": 3,
        "radio_only_artists": 1,
        "release_groups": 1,
        "radio_only_release_groups": 0,
        "recordings": 2,
        "tracks": 0,
        "radio_shows": 1,
        "radio_episodes": 1,
    }
    # The release group's radio appearances (none) and the recording's, with playback.
    [appearance] = client.get(f"/api/recordings/{heard['id']}/radio-appearances").json()
    assert appearance["playback"]["source_id"] == str(episode_track.source_id)


def test_timestamps_have_milliseconds_in_utc(client: TestClient) -> None:
    artist = make_artist(client)
    assert TIMESTAMP.match(artist["created_at"]) and TIMESTAMP.match(artist["updated_at"])


def test_radio_only_release_groups(client: TestClient, session: Session, audio_dir: Path) -> None:
    """An album the radio played a track of, without files (as an NTS import adds it from
    MusicBrainz), is radio-only, with its unplayed tracks; so is its artist. A library
    source on any of its recordings makes it (and its artist) a library album."""
    artist = make_artist(client, "Laurel Halo")
    album = make_release_group(client, artist, "Atlas")
    played = make_recording(client, artist, "Belleville")
    unplayed = make_recording(client, artist, "Sick Eros")
    make_track(client, album, played, 1)
    make_track(client, album, unplayed, 2)
    guest = make_artist(client, "Bergsonist")
    featured = make_recording(client, guest, "Guest Spot")
    make_track(client, album, featured, 3)
    by_hand = make_release_group(client, make_artist(client, "Hand Made"), "No Files")
    make_track(client, by_hand, make_recording(client, guest, "Untouched"), 1)
    episode_file = make_source(client, "file", uri=str(audio_dir / "song.m4a"))
    make_episode_track(session, episode_file, played["id"], 0)

    detail = client.get(f"/api/artists/{artist['id']}").json()
    assert detail["radio_only"] is True
    assert detail["counts"]["release_groups"] == 0
    assert detail["counts"]["radio_only_release_groups"] == 1
    url = f"/api/artists/{artist['id']}/release-groups"
    assert client.get(url).json() == []
    [listed] = client.get(url, params={"include_radio_only": True}).json()
    assert (listed["id"], listed["radio_only"]) == (album["id"], True)
    assert client.get(f"/api/release-groups/{album['id']}").json()["radio_only"] is True
    # The release group without files that no radio played stays a library album.
    assert client.get(f"/api/release-groups/{by_hand['id']}").json()["radio_only"] is False
    # The featured artist appears only on the radio-only album.
    guest_url = f"/api/artists/{guest['id']}/appearances"
    assert [rg["id"] for rg in client.get(guest_url).json()] == [by_hand["id"]]
    appearances = client.get(guest_url, params={"include_radio_only": True}).json()
    assert {(rg["id"], rg["radio_only"]) for rg in appearances} == {
        (album["id"], True),
        (by_hand["id"], False),
    }
    guest_counts = client.get(f"/api/artists/{guest['id']}").json()["counts"]
    assert (guest_counts["appearances"], guest_counts["radio_only_appearances"]) == (1, 1)
    # Hidden from lists and search, unless asked for; the unplayed track too.
    assert "Laurel Halo" not in {a["name"] for a in client.get("/api/artists").json()}
    assert not [h for h in client.get("/api/search?q=atlas").json() if h["type"] == "release_group"]
    hits = client.get("/api/search?q=atlas&include_radio_only=true").json()
    assert [h["id"] for h in hits if h["type"] == "release_group"] == [album["id"]]
    assert not [h for h in client.get("/api/search?q=sick eros").json() if h["type"] == "recording"]
    counts = client.get("/api/server").json()["counts"]
    assert (counts["release_groups"], counts["radio_only_release_groups"]) == (1, 1)

    # A file for the unplayed track: a library album, with every track of it.
    make_source(client, "file", uri=str(audio_dir / "album.flac"), recording_id=unplayed["id"])
    detail = client.get(f"/api/artists/{artist['id']}").json()
    assert detail["radio_only"] is False
    assert detail["counts"]["release_groups"] == 1
    assert [rg["radio_only"] for rg in client.get(url).json()] == [False]
    assert "Laurel Halo" in {a["name"] for a in client.get("/api/artists").json()}
    assert [r["title"] for r in client.get(f"/api/artists/{artist['id']}/recordings").json()] == [
        "Belleville",
        "Sick Eros",
    ]
