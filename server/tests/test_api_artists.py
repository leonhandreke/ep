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

    response = client.get(f"/artists/{artist['id']}")
    assert response.status_code == 200
    assert response.json() == {
        **artist,
        "counts": {
            "release_groups": 0,
            "loose_recordings": 0,
            "appearances": 0,
            "radio_episodes": 0,
        },
        "radio_only": False,
    }
    assert artist["link"] == f"[[artist:{mbid}|Nina Simone]]"


def test_original_name(client: TestClient) -> None:
    """Set, changed and cleared like the other fields; a PATCH without it keeps it."""
    artist = make_artist(client, "Shinichi Atobe", original_name="跡部進一")
    assert artist["original_name"] == "跡部進一"
    url = f"/artists/{artist['id']}"
    assert client.patch(url, json={"name": "Atobe"}).json()["original_name"] == "跡部進一"
    assert client.patch(url, json={"original_name": " "}).status_code == 422
    assert client.patch(url, json={"original_name": None}).json()["original_name"] is None


def test_create_artist_validation(client: TestClient) -> None:
    assert client.post("/artists", json={"name": " "}).status_code == 422
    assert client.post("/artists", json={"name": "X", "type": "robot"}).status_code == 422


def test_duplicate_mbid_conflicts(client: TestClient) -> None:
    mbid = str(uuid.uuid4())
    make_artist(client, "A", mbid=mbid)
    response = client.post("/artists", json={"name": "B", "mbid": mbid})
    assert response.status_code == 409
    assert "uq_artist_mbid" in response.json()["detail"]
    # The session is still usable after the conflict.
    make_artist(client, "C")


def test_get_missing_artist(client: TestClient) -> None:
    assert client.get(f"/artists/{uuid.uuid4()}").status_code == 404


def test_list_artists_by_sort_name_with_pagination(client: TestClient) -> None:
    make_artist(client, "The Beatles", sort_name="Beatles, The")
    make_artist(client, "Can")
    make_artist(client, "ABBA")
    names = [a["name"] for a in client.get("/artists").json()]
    assert names == ["ABBA", "The Beatles", "Can"]
    response = client.get("/artists", params={"limit": 1, "offset": 1})
    assert [a["name"] for a in response.json()] == ["The Beatles"]
    assert response.headers["X-Total-Count"] == "3"
    assert client.get("/artists", params={"q": "b"}).headers["X-Total-Count"] == "2"
    assert client.get("/artists", params={"limit": 0}).status_code == 422


def test_artist_position_in_the_list(client: TestClient) -> None:
    abba = make_artist(client, "ABBA")
    beatles = make_artist(client, "The Beatles", sort_name="Beatles, The")
    bjork = make_artist(client, "Björk")
    can = make_artist(client, "Can")

    def position(**params: str) -> dict:
        response = client.get("/artists/position", params=params)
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
    response = client.get("/artists/position", params={"id": bjork["id"], "q": "c"})
    assert response.status_code == 404  # filtered out
    assert client.get("/artists/position").status_code == 422
    both = {"id": abba["id"], "sort_name": "a"}
    assert client.get("/artists/position", params=both).status_code == 422


def test_update_artist(client: TestClient) -> None:
    artist = make_artist(client, "Prince", mbid=str(uuid.uuid4()), type="person")
    response = client.patch(
        f"/artists/{artist['id']}", json={"disambiguation": "US singer", "mbid": None}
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
    assert client.patch(f"/artists/{artist['id']}", json={"name": None}).status_code == 422
    assert client.patch(f"/artists/{uuid.uuid4()}", json={}).status_code == 404


def test_delete_artist(client: TestClient) -> None:
    artist = make_artist(client)
    post(client, f"/artists/{artist['id']}/external-ids", {"scheme": "spotify", "value": "x"})
    assert client.delete(f"/artists/{artist['id']}").status_code == 204
    assert client.get(f"/artists/{artist['id']}").status_code == 404
    assert client.delete(f"/artists/{artist['id']}").status_code == 404


def test_delete_credited_artist_conflicts(client: TestClient) -> None:
    artist = make_artist(client)
    recording = make_recording(client, artist)
    assert client.delete(f"/artists/{artist['id']}").status_code == 409
    # Once nothing uses the credit any more, the artist can go.
    assert client.delete(f"/recordings/{recording['id']}").status_code == 204
    assert client.delete(f"/artists/{artist['id']}").status_code == 204


def test_list_artist_release_groups(client: TestClient) -> None:
    nina = make_artist(client, "Nina Simone")
    other = make_artist(client, "Someone Else")
    make_release_group(client, nina, "Undated")
    make_release_group(client, nina, "Pastel Blues", date="1965-10")
    make_release_group(client, nina, "Little Girl Blue", date="1959")
    post(
        client,
        "/release-groups",
        {"title": "Duets", "artist_credit": credit(other, nina), "date": "1970"},
    )
    make_release_group(client, other, "Not Nina's")

    response = client.get(f"/artists/{nina['id']}/release-groups")
    assert response.status_code == 200
    titles = [rg["title"] for rg in response.json()]
    assert titles == ["Little Girl Blue", "Pastel Blues", "Duets", "Undated"]
    page = client.get(f"/artists/{nina['id']}/release-groups", params={"limit": 2, "offset": 1})
    assert [rg["title"] for rg in page.json()] == ["Pastel Blues", "Duets"]
    assert client.get(f"/artists/{uuid.uuid4()}/release-groups").status_code == 404


def test_list_artist_recordings(client: TestClient) -> None:
    nina = make_artist(client, "Nina Simone")
    other = make_artist(client, "Someone Else")
    release_group = make_release_group(client, nina)
    on_album = make_recording(client, nina, "Sinnerman")
    post(
        client,
        "/tracks",
        {"release_group_id": release_group["id"], "recording_id": on_album["id"], "position": 1},
    )
    make_recording(client, nina, "Loose Track")
    post(client, "/recordings", {"title": "Duet", "artist_credit": credit(other, nina)})
    make_recording(client, other, "Not Nina's")

    def titles(**params: int) -> list[str]:
        response = client.get(f"/artists/{nina['id']}/recordings", params=params)
        assert response.status_code == 200, response.text
        return [recording["title"] for recording in response.json()]

    assert titles() == ["Duet", "Loose Track", "Sinnerman"]
    assert titles(standalone=True) == ["Duet", "Loose Track"]
    assert titles(standalone=False) == ["Sinnerman"]
    assert titles(standalone=True, limit=1, offset=1) == ["Loose Track"]
    assert client.get(f"/artists/{uuid.uuid4()}/recordings").status_code == 404


def test_list_artist_appearances(client: TestClient) -> None:
    bonobo = make_artist(client, "Bonobo")
    rhye = make_artist(client, "Rhye")
    migration = make_release_group(client, bonobo, "Migration", date="2017")
    black_sands = make_release_group(client, bonobo, "Black Sands", date="2010")
    woman = make_release_group(client, rhye, "Woman", date="2013")
    featured = post(
        client, "/recordings", {"title": "Break Apart", "artist_credit": credit(bonobo, rhye)}
    )
    make_track(client, migration, featured, 1)
    make_track(
        client,
        migration,
        post(client, "/recordings", {"title": "Second", "artist_credit": credit(bonobo, rhye)}),
        2,
    )
    make_track(client, black_sands, make_recording(client, bonobo, "Kiara"))
    make_track(client, woman, featured)  # Rhye's own album: not an appearance

    def titles(artist: dict) -> list[str]:
        response = client.get(f"/artists/{artist['id']}/appearances")
        assert response.status_code == 200, response.text
        return [rg["title"] for rg in response.json()]

    assert titles(rhye) == ["Migration"]
    assert titles(bonobo) == ["Woman"]
    rhye_counts = client.get(f"/artists/{rhye['id']}").json()["counts"]
    assert rhye_counts["appearances"] == 1
    assert rhye_counts["release_groups"] == 1
    assert client.get(f"/artists/{uuid.uuid4()}/appearances").status_code == 404


def test_list_artists_leaves_out_artists_that_only_appear(client: TestClient) -> None:
    """An artist only featured on others' albums is not in the list (nor has a position
    in it); one with an album or a recording of its own is, and so is one without any."""
    bonobo = make_artist(client, "Bonobo")
    rhye = make_artist(client, "Rhye")
    loose = make_artist(client, "Loose")
    make_artist(client, "Empty")
    migration = make_release_group(client, bonobo, "Migration")
    featured = post(
        client, "/recordings", {"title": "Break Apart", "artist_credit": credit(bonobo, rhye)}
    )
    make_track(client, migration, featured, 1)
    duet = post(client, "/recordings", {"title": "Duet", "artist_credit": credit(bonobo, loose)})
    make_track(client, migration, duet, 2)
    make_recording(client, loose, "Single")  # a track of its own, on no album

    def names(**params: str) -> list[str]:
        response = client.get("/artists", params=params)
        assert response.status_code == 200, response.text
        return [artist["name"] for artist in response.json()]

    assert names() == ["Bonobo", "Empty", "Loose"]
    assert names(q="rhye") == []
    position = client.get("/artists/position", params={"id": rhye["id"]})
    assert position.status_code == 404
    assert client.get(f"/artists/{rhye['id']}").status_code == 200  # still has a page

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
    detail = client.get(f"/artists/{bjork['id']}").json()
    assert detail["counts"] == {
        "release_groups": 1,
        "loose_recordings": 1,
        "appearances": 0,
        "radio_episodes": 0,
    }
    radio_detail = client.get(f"/artists/{radio['id']}").json()
    assert radio_detail["radio_only"] is True
    assert radio_detail["counts"]["radio_episodes"] == 1
    assert radio_detail["counts"]["loose_recordings"] == 0  # radio-only ones are hidden

    names = [a["name"] for a in client.get("/artists", params={"q": "BJORK"}).json()]
    assert names == ["Björk", "Brant Bjork"]
    assert client.get("/artists", params={"q": "laurel"}).json() == []
    assert len(client.get("/artists", params={"q": "laurel", "include_radio_only": True}).json())

    server = client.get("/server").json()
    assert server["version"]
    assert server["counts"] == {
        "artists": 3,
        "radio_only_artists": 1,
        "release_groups": 1,
        "recordings": 2,
        "tracks": 0,
        "radio_shows": 1,
        "radio_episodes": 1,
    }
    assert server["library_dir"]["host_path"] == server["library_dir"]["path"]
    # The release group's radio appearances (none) and the recording's, with playback.
    [appearance] = client.get(f"/recordings/{heard['id']}/radio-appearances").json()
    assert appearance["playback"]["source_id"] == str(episode_track.source_id)


def test_timestamps_have_milliseconds_in_utc(client: TestClient) -> None:
    artist = make_artist(client)
    assert TIMESTAMP.match(artist["created_at"]) and TIMESTAMP.match(artist["updated_at"])
