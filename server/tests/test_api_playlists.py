"""Playlists: CRUD, items of both kinds, order, filters, and items going with what they
point at."""

import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.helpers import (
    make_artist,
    make_recording,
    make_release_group,
    make_track,
    post,
    radio_episode,
)


def playlist_library(client: TestClient, audio_dir: Path) -> dict[str, Any]:
    """A recording on an album (playable from its own file), and a second album track."""
    nina = make_artist(client)
    album = make_release_group(client, nina)
    song = make_recording(client, nina, length_ms=3000)
    track = make_track(client, album, song, title="Sinnerman (Live)")
    post(
        client,
        "/api/sources",
        {"kind": "file", "uri": "ep://audio/song.mp3", "recording_id": song["id"]},
    )
    other = make_recording(client, nina, "Lilac Wine", length_ms=2000)
    other_track = make_track(client, album, other, 2)
    return {
        "nina": nina,
        "album": album,
        "song": song,
        "track": track,
        "other": other,
        "other_track": other_track,
    }


def playlist(client: TestClient, name: str = "Night") -> dict[str, Any]:
    return post(client, "/api/playlists", {"name": name})


def add(client: TestClient, playlist_id: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/api/playlists/{playlist_id}/items", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_playlist_crud(client: TestClient) -> None:
    b = playlist(client, "b side")
    assert b["item_count"] == 0 and b["length_ms"] == 0 and b["matching_item_ids"] == []
    a = playlist(client, "A side")
    assert client.post("/api/playlists", json={"name": "  "}).status_code == 422
    assert [p["name"] for p in client.get("/api/playlists").json()] == ["A side", "b side"]

    response = client.patch(f"/api/playlists/{b['id']}", json={"name": "B side"})
    assert response.status_code == 200 and response.json()["name"] == "B side"
    assert client.patch(f"/api/playlists/{b['id']}", json={"name": None}).status_code == 422
    detail = client.get(f"/api/playlists/{b['id']}").json()
    assert detail["name"] == "B side" and detail["items"] == []

    assert client.delete(f"/api/playlists/{a['id']}").status_code == 204
    assert client.get(f"/api/playlists/{a['id']}").status_code == 404
    assert client.delete(f"/api/playlists/{a['id']}").status_code == 404
    assert client.patch(f"/api/playlists/{uuid.uuid4()}", json={"name": "x"}).status_code == 404


def test_items_of_both_kinds(client: TestClient, session: Session, audio_dir: Path) -> None:
    lib = playlist_library(client, audio_dir)
    [matched, unmatched] = radio_episode(
        session,
        "ep://audio/album.flac",
        [
            ("Nina Simone", "Sinnerman", uuid.UUID(lib["song"]["id"]), 1000, 2500),
            ("Somebody", "Untitled", None, 2500, None),
        ],
    )
    night = playlist(client)

    # A track (its recording follows), then an episode track, then one inserted first.
    detail = add(client, night["id"], track_id=lib["track"]["id"])
    [item] = detail["items"]
    assert item["kind"] == "recording" and item["position"] == 0
    assert item["recording"]["id"] == lib["song"]["id"]
    assert item["track_id"] == lib["track"]["id"]
    assert item["release_group"]["id"] == lib["album"]["id"]
    assert item["title"] == "Sinnerman (Live)" and item["artist"] == "Nina Simone"
    assert item["length_ms"] == 3000
    assert item["recording"]["playability"]["state"] == "file"
    assert item["playback"] == item["recording"]["playability"]["playback"]
    assert detail["updated_at"] > night["updated_at"]

    detail = add(client, night["id"], episode_track_id=str(matched.id))
    radio = detail["items"][1]
    assert radio["kind"] == "episode_track" and radio["recording"]["id"] == lib["song"]["id"]
    assert radio["episode_track"]["track"]["id"] == str(matched.id)
    assert radio["episode_track"]["track"]["state"] == "in_library"
    assert radio["episode_track"]["episode"]["name"] == "Episode night"
    assert radio["episode_track"]["show"]["name"] == "Late Night Tapes"
    assert radio["release_group"] is None and radio["track_id"] is None
    # Plays the slice of the episode, not the recording's file.
    assert radio["playback"]["source_id"] == str(matched.source_id)
    assert (radio["playback"]["start_ms"], radio["playback"]["end_ms"]) == (1000, 2500)
    assert radio["length_ms"] == 1500 and radio["title"] == "Sinnerman"

    detail = add(client, night["id"], episode_track_id=str(unmatched.id), position=0)
    first = detail["items"][0]
    assert first["kind"] == "episode_track" and first["recording"] is None
    assert (first["title"], first["artist"]) == ("Untitled", "Somebody")
    assert first["length_ms"] is None and first["playback"]["end_ms"] is None
    # The same recording again (without its album), past the end: appended.
    detail = add(client, night["id"], recording_id=lib["song"]["id"], position=99)
    assert [i["position"] for i in detail["items"]] == [0, 1, 2, 3]
    assert [i["kind"] for i in detail["items"]] == [
        "episode_track",
        "recording",
        "episode_track",
        "recording",
    ]
    last = detail["items"][3]
    assert last["track_id"] is None and last["title"] == "Sinnerman"
    assert detail["item_count"] == 4 and detail["length_ms"] == 3000 + 1500 + 3000
    [summary] = client.get("/api/playlists").json()
    assert (summary["item_count"], summary["length_ms"]) == (4, 7500)
    assert client.get(f"/api/playlists/{night['id']}").json() == detail


def test_item_validation(client: TestClient, session: Session, audio_dir: Path) -> None:
    lib = playlist_library(client, audio_dir)
    [episode_track, untimed] = radio_episode(
        session, "ep://audio/album.flac", [("A", "B", None, 0, 1000), ("C", "D", None, None, None)]
    )
    night = playlist(client)
    path = f"/api/playlists/{night['id']}/items"
    for body in (
        {},
        {"recording_id": lib["song"]["id"], "episode_track_id": str(episode_track.id)},
        {"track_id": lib["track"]["id"], "episode_track_id": str(episode_track.id)},
        {"recording_id": str(uuid.uuid4())},
        {"track_id": str(uuid.uuid4())},
        {"episode_track_id": str(uuid.uuid4())},
        # A track of another recording.
        {"recording_id": lib["song"]["id"], "track_id": lib["other_track"]["id"]},
    ):
        response = client.post(path, json=body)
        assert response.status_code == 422, body
    assert client.get(f"/api/playlists/{night['id']}").json()["items"] == []
    # An episode track without a time range is added all the same; it does not play.
    [item] = add(client, night["id"], episode_track_id=str(untimed.id))["items"]
    assert item["kind"] == "episode_track" and item["recording"] is None
    assert (item["title"], item["artist"]) == ("D", "C")
    assert item["playback"] is None and item["length_ms"] is None
    response = client.post(
        f"/api/playlists/{uuid.uuid4()}/items", json={"episode_track_id": str(episode_track.id)}
    )
    assert response.status_code == 404


def test_remove_and_reorder(client: TestClient, audio_dir: Path) -> None:
    lib = playlist_library(client, audio_dir)
    night, other = playlist(client), playlist(client, "Other")
    for recording in ("song", "other", "song"):
        detail = add(client, night["id"], recording_id=lib[recording]["id"])
    ids = [item["id"] for item in detail["items"]]
    other_item = add(client, other["id"], recording_id=lib["song"]["id"])["items"][0]["id"]

    path = f"/api/playlists/{night['id']}/items/order"
    for bad in (ids[:2], [ids[0], ids[0], ids[1]], [*ids[:2], other_item], [*ids, ids[0]]):
        assert client.put(path, json={"item_ids": bad}).status_code == 422, bad
    response = client.put(path, json={"item_ids": ids[::-1]})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == ids[::-1]
    assert [item["position"] for item in response.json()["items"]] == [0, 1, 2]

    path = f"/api/playlists/{night['id']}/items"
    assert client.delete(path).status_code == 422  # none given
    # All or nothing: an item of another playlist, or none at all, is a 404.
    for bad in (other_item, str(uuid.uuid4())):
        response = client.delete(path, params={"item_id": [ids[0], bad]})
        assert response.status_code == 404, bad
    assert len(client.get(f"/api/playlists/{night['id']}").json()["items"]) == 3
    response = client.delete(path, params={"item_id": [ids[1]]})
    assert response.status_code == 200
    items = response.json()["items"]
    assert [(i["id"], i["position"]) for i in items] == [(ids[2], 0), (ids[0], 1)]
    # Several at once, duplicates fine.
    response = client.delete(path, params={"item_id": [ids[2], ids[0], ids[2]]})
    assert response.status_code == 200 and response.json()["items"] == []
    add(client, night["id"], recording_id=lib["song"]["id"])
    # Deleting a playlist leaves the other's items and the recordings alone.
    assert client.delete(f"/api/playlists/{night['id']}").status_code == 204
    assert len(client.get(f"/api/playlists/{other['id']}").json()["items"]) == 1
    assert client.get(f"/api/recordings/{lib['song']['id']}").status_code == 200


def test_filters(client: TestClient, session: Session, audio_dir: Path) -> None:
    lib = playlist_library(client, audio_dir)
    [episode_track] = radio_episode(
        session, "ep://audio/album.flac", [("A", "B", uuid.UUID(lib["song"]["id"]), 0, 1000)]
    )
    night, day, empty = playlist(client, "Night"), playlist(client, "Day"), playlist(client, "E")
    add(client, night["id"], recording_id=lib["song"]["id"])
    add(client, night["id"], recording_id=lib["other"]["id"])
    twice = add(client, night["id"], track_id=lib["track"]["id"])["items"]
    # An episode track matched to the recording is not the recording.
    radio = add(client, day["id"], episode_track_id=str(episode_track.id))["items"][0]

    found = client.get("/api/playlists", params={"recording_id": lib["song"]["id"]}).json()
    assert [(p["name"], p["matching_item_ids"]) for p in found] == [
        ("Night", [twice[0]["id"], twice[2]["id"]])
    ]
    assert found[0]["item_count"] == 3
    found = client.get("/api/playlists", params={"episode_track_id": str(episode_track.id)}).json()
    assert [(p["name"], p["matching_item_ids"]) for p in found] == [("Day", [radio["id"]])]
    assert client.get("/api/playlists", params={"recording_id": str(uuid.uuid4())}).json() == []
    every = client.get("/api/playlists").json()
    assert [p["name"] for p in every] == ["Day", "E", "Night"]
    assert all(p["matching_item_ids"] == [] for p in every)
    assert empty["id"] in {p["id"] for p in every}


def test_items_go_with_what_they_point_at(
    client: TestClient, session: Session, audio_dir: Path
) -> None:
    lib = playlist_library(client, audio_dir)
    nina = lib["nina"]
    loose = make_recording(client, nina, "Loose")  # no track, no source: deletable
    radio_only = make_recording(client, nina, "Radio only")
    [episode_track, kept] = radio_episode(
        session,
        "ep://audio/album.flac",
        [
            ("A", "B", None, 0, 1000),
            ("Nina Simone", "Radio only", uuid.UUID(radio_only["id"]), 1000, 2000),
        ],
    )
    night = playlist(client)
    add(client, night["id"], episode_track_id=str(episode_track.id))
    add(client, night["id"], recording_id=loose["id"])
    add(client, night["id"], track_id=lib["track"]["id"])
    # The radio-only recording as a recording, and its episode track.
    add(client, night["id"], recording_id=radio_only["id"])
    detail = add(client, night["id"], episode_track_id=str(kept.id))
    assert len(detail["items"]) == 5

    assert client.delete(f"/api/recordings/{loose['id']}").status_code == 204
    assert client.delete(f"/api/tracks/{lib['track']['id']}").status_code == 204
    items = client.get(f"/api/playlists/{night['id']}").json()["items"]
    assert [i["kind"] for i in items] == [
        "episode_track",
        "recording",
        "recording",
        "episode_track",
    ]
    assert items[1]["recording"]["id"] == lib["song"]["id"]
    assert items[1]["track_id"] is None and items[1]["release_group"] is None
    assert [i["position"] for i in items] == [0, 1, 2, 3]

    # Deleting the episode takes its episode tracks' items; the radio-only recording in the
    # playlist is kept (``delete_unused_recordings``), with nothing to play.
    episode_id = items[0]["episode_track"]["episode"]["id"]
    assert client.delete(f"/api/radio/episodes/{episode_id}").status_code == 204
    items = client.get(f"/api/playlists/{night['id']}").json()["items"]
    assert [i["recording"]["id"] for i in items] == [lib["song"]["id"], radio_only["id"]]
    assert items[1]["recording"]["playability"]["state"] == "no_source"
    assert items[1]["playback"] is None
    assert client.get(f"/api/recordings/{radio_only['id']}").status_code == 200
    # The next write renumbers the stored positions.
    detail = add(client, night["id"], recording_id=lib["other"]["id"])
    assert [i["position"] for i in detail["items"]] == [0, 1, 2]


def test_recordings_say_whether_on_radio_and_in_a_playlist(
    client: TestClient, session: Session, audio_dir: Path
) -> None:
    """``played_on_radio`` and ``in_playlist`` on every read of a recording (the tracks
    column's markers); an episode track in a playlist does not put its recording in one,
    and the flags hold inside a playlist's own items and an episode's tracklist."""
    lib = playlist_library(client, audio_dir)
    song, other = lib["song"]["id"], lib["other"]["id"]
    [entry] = radio_episode(
        session, "ep://audio/album.flac", [("Nina Simone", "Sinnerman", uuid.UUID(other), 0, 1000)]
    )

    def flags() -> dict[str, tuple[bool, bool]]:
        tracks = client.get(f"/api/release-groups/{lib['album']['id']}/tracks").json()
        return {
            t["recording"]["id"]: (t["recording"]["played_on_radio"], t["recording"]["in_playlist"])
            for t in tracks
        }

    assert flags() == {song: (False, False), other: (True, False)}
    night = playlist(client)
    detail = add(client, night["id"], episode_track_id=str(entry.id))
    assert detail["items"][0]["recording"]["played_on_radio"] is True
    assert flags() == {song: (False, False), other: (True, False)}
    detail = add(client, night["id"], track_id=lib["track"]["id"])
    assert detail["items"][1]["recording"]["in_playlist"] is True
    assert flags() == {song: (False, True), other: (True, False)}
    recording = client.get(f"/api/recordings/{song}").json()
    assert (recording["played_on_radio"], recording["in_playlist"]) == (False, True)

    client.delete(
        f"/api/playlists/{night['id']}/items", params={"item_id": detail["items"][1]["id"]}
    )
    assert flags() == {song: (False, False), other: (True, False)}
