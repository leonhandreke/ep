import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.models import ArtistCredit, RadioEpisodeTrack
from tests.helpers import (
    credit,
    make_artist,
    make_recording,
    make_release_group,
    make_track,
    post,
    radio_episode,
)


def test_create_and_get_recording(client: TestClient) -> None:
    nina = make_artist(client)
    mbid = str(uuid.uuid4())
    recording = make_recording(client, nina, mbid=mbid, length_ms=622_000)
    assert recording["mbid"] == mbid
    assert recording["length_ms"] == 622_000
    assert recording["artist_credit"]["name"] == "Nina Simone"

    response = client.get(f"/api/recordings/{recording['id']}")
    assert response.status_code == 200
    no_source = {
        "state": "no_source",
        "playback": None,
        "episode_track": None,
        "link": None,
        "missing_file_source_id": None,
    }
    # A standalone recording, metadata only.
    assert response.json() == {
        **recording,
        "tracks": [],
        "playability": no_source,
        "cover_url": None,
    }
    assert client.get(f"/api/recordings/{uuid.uuid4()}").status_code == 404


def test_recording_lists_its_tracks(client: TestClient) -> None:
    nina = make_artist(client)
    recording = make_recording(client, nina)
    undated = make_release_group(client, nina, "Bootleg")
    best_of = make_release_group(client, nina, "Best Of", type="compilation", date="1990")
    pastel = make_release_group(client, nina, "Pastel Blues", date="1965-10")
    make_track(client, best_of, recording, 3, title="Sinnerman (Edit)")
    make_track(client, undated, recording, 2, disc=2)
    make_track(client, undated, recording, 1, disc=2)
    make_track(client, pastel, recording, 10)

    # By release group, oldest first and undated last, then disc and position.
    tracks = client.get(f"/api/recordings/{recording['id']}").json()["tracks"]
    assert [(t["release_group"]["title"], t["position"], t["title"]) for t in tracks] == [
        ("Pastel Blues", 10, None),
        ("Best Of", 3, "Sinnerman (Edit)"),
        ("Bootleg", 1, None),
        ("Bootleg", 2, None),
    ]


def test_create_recording_validation(client: TestClient) -> None:
    nina = make_artist(client)
    body = {"title": "X", "artist_credit": credit(nina)}
    assert client.post("/api/recordings", json={**body, "length_ms": -1}).status_code == 422
    assert client.post("/api/recordings", json={**body, "title": ""}).status_code == 422
    assert client.post("/api/recordings", json={"title": "X"}).status_code == 422


def test_update_recording(client: TestClient, session: Session) -> None:
    nina = make_artist(client)
    other = make_artist(client, "Other")
    recording = make_recording(client, nina, length_ms=1)
    response = client.patch(
        f"/api/recordings/{recording['id']}",
        json={
            "length_ms": None,
            "artist_credit": [{"artist_id": other["id"], "credited_name": "O"}],
        },
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["length_ms"] is None
    assert updated["title"] == "Sinnerman"
    assert updated["artist_credit"]["name"] == "O"
    assert [c.name for c in session.exec(select(ArtistCredit))] == ["O"]
    assert (
        client.patch(f"/api/recordings/{recording['id']}", json={"title": None}).status_code == 422
    )
    assert client.patch(f"/api/recordings/{uuid.uuid4()}", json={}).status_code == 404


def test_delete_recording(client: TestClient, session: Session) -> None:
    nina = make_artist(client)
    recording = make_recording(client, nina)
    release_group = make_release_group(client, nina)
    track = make_track(client, release_group, recording)

    assert client.delete(f"/api/recordings/{recording['id']}").status_code == 409
    assert client.delete(f"/api/tracks/{track['id']}").status_code == 204
    assert client.delete(f"/api/recordings/{recording['id']}").status_code == 204
    assert client.get(f"/api/recordings/{recording['id']}").status_code == 404
    assert client.delete(f"/api/recordings/{recording['id']}").status_code == 404
    # The release group still uses the credit.
    assert len(session.exec(select(ArtistCredit)).all()) == 1


def test_create_and_get_track(client: TestClient) -> None:
    nina = make_artist(client)
    release_group = make_release_group(client, nina)
    recording = make_recording(client, nina)
    track = make_track(client, release_group, recording, 0)  # pregap tracks are position 0
    assert track["disc"] == 1
    assert track["position"] == 0
    assert track["release_group_id"] == release_group["id"]
    assert track["recording"] == recording
    assert client.get(f"/api/tracks/{track['id']}").json() == track
    assert client.get(f"/api/tracks/{uuid.uuid4()}").status_code == 404


def test_create_track_validation(client: TestClient) -> None:
    nina = make_artist(client)
    release_group = make_release_group(client, nina)
    recording = make_recording(client, nina)
    body = {"release_group_id": release_group["id"], "recording_id": recording["id"]}

    def create(**fields: object) -> int:
        return client.post("/api/tracks", json={**body, "position": 1, **fields}).status_code

    assert create(disc=0) == 422
    assert create(position=-1) == 422
    assert create(release_group_id=str(uuid.uuid4())) == 422
    assert create(recording_id=str(uuid.uuid4())) == 422
    assert create() == 201
    assert create() == 409  # same disc and position
    assert create(disc=2) == 201


def test_update_track(client: TestClient) -> None:
    nina = make_artist(client)
    release_group = make_release_group(client, nina)
    first = make_recording(client, nina, "First")
    second = make_recording(client, nina, "Second")
    track = make_track(client, release_group, first, 1, title="Override")
    make_track(client, release_group, first, 2)

    response = client.patch(
        f"/api/tracks/{track['id']}", json={"recording_id": second["id"], "title": None, "disc": 2}
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["recording"]["title"] == "Second"
    assert updated["title"] is None
    assert (updated["disc"], updated["position"]) == (2, 1)

    url = f"/api/tracks/{track['id']}"
    assert client.patch(url, json={"disc": 1, "position": 2}).status_code == 409
    assert client.patch(url, json={"recording_id": str(uuid.uuid4())}).status_code == 422
    assert client.patch(url, json={"position": None}).status_code == 422
    assert client.patch(f"/api/tracks/{uuid.uuid4()}", json={}).status_code == 404


def test_delete_track(client: TestClient) -> None:
    nina = make_artist(client)
    track = make_track(client, make_release_group(client, nina), make_recording(client, nina))
    assert client.delete(f"/api/tracks/{track['id']}").status_code == 204
    assert client.delete(f"/api/tracks/{track['id']}").status_code == 404


def test_unknown_track_reference_is_a_validation_error(client: TestClient) -> None:
    nina = make_artist(client)
    track = make_track(client, make_release_group(client, nina), make_recording(client, nina))
    missing = str(uuid.uuid4())
    response = client.patch(f"/api/tracks/{track['id']}", json={"recording_id": missing})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "recording_id"]


def test_track_order_and_new_tracks(client: TestClient) -> None:
    bjork = make_artist(client, "Björk")
    album = make_release_group(client, bjork, "Medúlla")
    first = post(
        client,
        "/api/tracks",
        {"release_group_id": album["id"], "new_recording": {"title": "Pleasure Is All Mine"}},
    )
    assert first["position"] == 1
    assert first["recording"]["artist_credit"]["name"] == "Björk"  # the album's credit
    second = post(
        client,
        "/api/tracks",
        {
            "release_group_id": album["id"],
            "new_recording": {
                "title": "Where Is the Line",
                "artist_credit": [
                    {"artist_id": bjork["id"], "join_phrase": " feat. "},
                    {"new_artist": {"name": "Robert Wyatt"}},
                ],
            },
        },
    )
    assert second["position"] == 2
    assert second["recording"]["artist_credit"]["name"] == "Björk feat. Robert Wyatt"
    both = {"release_group_id": album["id"], "recording_id": first["recording"]["id"]}
    response = client.post("/api/tracks", json={**both, "new_recording": {"title": "x"}})
    assert response.status_code == 422

    url = f"/api/release-groups/{album['id']}/track-order"
    body = {
        "tracks": [
            {"id": second["id"], "disc": 1, "position": 1},
            {"id": first["id"], "disc": 2, "position": 1},
        ]
    }
    reordered = client.put(url, json=body).json()
    assert [(t["id"], t["disc"], t["position"]) for t in reordered] == [
        (second["id"], 1, 1),
        (first["id"], 2, 1),
    ]
    assert client.put(url, json={"tracks": body["tracks"][:1]}).status_code == 422
    same = [{**place, "disc": 1, "position": 1} for place in body["tracks"]]
    assert client.put(url, json={"tracks": same}).status_code == 422


def test_merge_recordings(client: TestClient, session: Session) -> None:
    """Merging moves everything that refers to a recording to the other one (radio
    entry and slice, file, track, playlist item, ISRC, tag, note, links) and deletes it;
    the other keeps its title and gains the MBID. Two MBIDs, or itself: 409."""
    nina = make_artist(client)
    album = make_release_group(client, nina, "Pastel Blues")
    merged = make_recording(client, nina, "Sinnerman (radio)")
    into = make_recording(client, nina, "Sinnerman", length_ms=622_000)
    mbid = str(uuid.uuid4())
    client.patch(f"/api/recordings/{merged['id']}", json={"mbid": mbid})
    make_track(client, album, merged, 1)
    [entry] = radio_episode(
        session, "ep://audio/night.opus", [("Nina", "Sinnerman", uuid.UUID(merged["id"]), 0, 1000)]
    )
    file = post(
        client,
        "/api/sources",
        {
            "kind": "youtube",
            "uri": "https://www.youtube.com/watch?v=s",
            "recording_id": merged["id"],
        },
    )
    isrc = {"scheme": "isrc", "value": "USRC16500001"}
    post(client, f"/api/recordings/{merged['id']}/external-ids", isrc)
    post(client, f"/api/recordings/{into['id']}/external-ids", isrc)
    client.post(f"/api/entity-tags/recording/{merged['id']}", json={"name": "Night"})
    night = post(client, "/api/playlists", {"name": "Night"})
    post(client, f"/api/playlists/{night['id']}/items", {"recording_id": merged["id"]})
    link = f"[[recording:{merged['id']}|the radio one]]"
    client.put(f"/api/notes/artist/{nina['id']}", json={"body": f"Hear {link}"})
    client.put(f"/api/notes/recording/{merged['id']}", json={"body": "Played at night."})
    client.put(f"/api/notes/recording/{into['id']}", json={"body": "The album take."})

    response = client.post(f"/api/recordings/{merged['id']}/merge-into/{into['id']}")
    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Sinnerman" and response.json()["mbid"] == mbid
    assert client.get(f"/api/recordings/{merged['id']}").status_code == 404
    session.expire_all()
    assert str(session.get_one(RadioEpisodeTrack, entry.id).recording_id) == into["id"]
    sources = client.get(f"/api/recordings/{into['id']}/sources").json()
    assert {file["id"], str(entry.source_id)} <= {s["source"]["id"] for s in sources}
    assert [
        t["release_group"]["id"]
        for t in client.get(f"/api/recordings/{into['id']}").json()["tracks"]
    ] == [album["id"]]
    assert [
        e["value"] for e in client.get(f"/api/recordings/{into['id']}/external-ids").json()
    ] == [isrc["value"]]
    assert [t["name"] for t in client.get(f"/api/entity-tags/recording/{into['id']}").json()] == [
        "Night"
    ]
    items = client.get(f"/api/playlists/{night['id']}").json()["items"]
    assert [item["recording"]["id"] for item in items] == [into["id"]]
    note = client.get(f"/api/notes/recording/{into['id']}").json()
    assert note["body"] == "The album take.\n\nPlayed at night."
    [backlink] = client.get(f"/api/backlinks/recording/{into['id']}").json()
    assert backlink["source"]["id"] == nina["id"]
    artist_note = client.get(f"/api/notes/artist/{nina['id']}").json()
    assert artist_note["body"] == f"Hear [[recording:{mbid}|the radio one]]"
    [artist_link] = artist_note["links"]
    assert artist_link["target"]["id"] == into["id"]

    other = make_recording(client, nina, "Sinnerman (live)", mbid=str(uuid.uuid4()))
    assert client.post(f"/api/recordings/{other['id']}/merge-into/{into['id']}").status_code == 409
    assert client.post(f"/api/recordings/{into['id']}/merge-into/{into['id']}").status_code == 409
    assert client.post(f"/api/recordings/{uuid.uuid4()}/merge-into/{into['id']}").status_code == 404
