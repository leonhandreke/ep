"""The review queue of MusicBrainz candidates (``ep.match_review``, ``/match-review``):
the NTS import stores none (radio gives up on near misses, the user's decision) and
drops open ones; candidates stored on radio entries (as earlier imports did) are
accepted, rejected, searched, and decisions kept by imports again."""

import uuid
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.api.deps import get_musicbrainz
from ep.importers.albums import AlbumFinder
from ep.importers.mb_releases import library_releases
from ep.main import app
from ep.match_review import store_candidates
from ep.metadata.musicbrainz import cover_art_url
from ep.models import (
    MatchCandidate,
    MatchCandidateReason,
    MatchCandidateState,
    MusicBrainzLookup,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Track,
)
from tests.fakes import NTS_EPISODE, png_bytes
from tests.helpers import make_artist, make_recording, radio_episode
from tests.imports import _episode_data, _serve, count, episode_tracks, start
from tests.mock_musicbrainz import (
    AREA_GREEN_LIGHT,
    AREA_GREEN_LIGHT_COMPILATION,
    FRAGMENTS_OF_THE_MORNING,
    MOVEMENT_1_DJ_MIX,
    MockMusicBrainz,
)

# Entries of the NTS fixture episode made near misses.
GREEN_LIGHT = 2  # Area "Green Light", detected playing 60 s: both recordings too long
MOVEMENT = 4  # "Movement 1": only a DJ-mix recording fits


@pytest.fixture
def mb(client: TestClient) -> Iterator[MockMusicBrainz]:
    """The API's MusicBrainz client, with the cover of "Fragments of the Morning"."""
    mock = MockMusicBrainz()
    mock.covers[cover_art_url("release", uuid.UUID(FRAGMENTS_OF_THE_MORNING))] = png_bytes()
    app.dependency_overrides[get_musicbrainz] = lambda: mock
    yield mock
    del app.dependency_overrides[get_musicbrainz]


def _seed(session: Session) -> None:
    """The near misses' candidates, as earlier imports stored them: both "Green Light"
    recordings (too long), and the DJ-mix "Movement 1"."""
    mb = MockMusicBrainz()
    finder = AlbumFinder(mb, mb.get_release, library_releases(session))
    how = "search by title and artist"
    green = mb.search_recordings('recording:"Green Light" AND artist:"Area"')
    movement = mb.search_recordings('recording:"Movement 1"')
    tracks = episode_tracks(session)
    store_candidates(
        tracks[GREEN_LIGHT],
        [
            finder.candidate(hit, MatchCandidateReason.duration, "too long", how, 100.0)
            for hit in green
            if str(hit.id) in (AREA_GREEN_LIGHT_COMPILATION, AREA_GREEN_LIGHT)
        ],
    )
    store_candidates(
        tracks[MOVEMENT],
        [
            finder.candidate(hit, MatchCandidateReason.unsure, "a DJ mix", how, 100.0)
            for hit in movement
            if str(hit.id) == MOVEMENT_1_DJ_MIX
        ],
    )
    session.commit()


@pytest.fixture
def imported(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, Any],
) -> dict[str, Any]:
    """The episode imported with two near misses, which the import gives up on, and
    their candidates stored as earlier imports did (``_seed``); the job."""
    data = _episode_data()
    results = data["embeds"]["tracklist"]["results"]
    results[GREEN_LIGHT - 1].update(artist="Area", title="Green Light", duration=60)
    results[GREEN_LIGHT - 1].pop("isrc_id", None)
    results[MOVEMENT - 1].update(artist="Floating Points & Pharoah Sanders", title="Movement 1")
    results[MOVEMENT - 1].pop("isrc_id", None)
    _serve(responses, data)
    job = start(client)
    run_nts()
    assert _queue(client) == []  # radio feeds the queue nothing
    _seed(session)
    return job


def _queue(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/match-review")
    assert response.status_code == 200, response.text
    assert response.headers["X-Total-Count"] == str(len(response.json()))
    assert client.get("/api/imports/summary").json()["match_review"] == len(response.json())
    return response.json()


def _post(client: TestClient, entry: dict[str, Any], body: dict[str, Any]) -> httpx2.Response:
    return client.post(f"/api/match-review/{entry['episode_track_id']}", json=body)


def test_queued_entries(client: TestClient, session: Session, imported: Any) -> None:
    """The entries with open candidates, as the queue shows them."""
    queue = _queue(client)
    assert [(e["position"], e["title_text"]) for e in queue] == [
        (GREEN_LIGHT, "Green Light"),
        (MOVEMENT, "Movement 1"),
    ]
    green_light = queue[0]
    assert green_light["musicbrainz_lookup"] == "rejected"
    assert green_light["playback"] is not None and green_light["start_ms"] == 430_000
    assert green_light["episode"]["url"] == NTS_EPISODE
    assert green_light["recording"]["title"] == "Green Light"  # made from the text
    assert [
        (c["recording_mbid"], c["reason"], c["release_title"], c["release_addable"])
        for c in green_light["candidates"]
    ] == [
        (
            AREA_GREEN_LIGHT_COMPILATION,
            "duration",
            "Doctor Death\u2019s Volume IV: The Marvels of Insect Life",
            False,
        ),
        (AREA_GREEN_LIGHT, "duration", "Fragments of the Morning", True),
    ]
    assert queue[1]["candidates"][0]["recording_mbid"] == MOVEMENT_1_DJ_MIX
    assert queue[1]["candidates"][0]["reason"] == "unsure"


def test_import_drops_open_candidates(
    client: TestClient, session: Session, imported: Any, run_nts: Any
) -> None:
    """Importing the episode again drops the open candidates (radio does not feed the
    queue) and keeps the decided ones."""
    green_light, _ = _queue(client)
    rejected = green_light["candidates"][0]["id"]
    row = session.get_one(MatchCandidate, uuid.UUID(rejected))
    row.state = MatchCandidateState.rejected
    session.commit()
    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    assert _queue(client) == []
    tracks = episode_tracks(session)
    assert [c.id for c in tracks[GREEN_LIGHT].candidates] == [uuid.UUID(rejected)]
    assert tracks[MOVEMENT].candidates == []


def test_accept_adds_mbid_album_and_cover(
    client: TestClient, session: Session, imported: Any, mb: MockMusicBrainz, run_nts: Any
) -> None:
    """Accepting does what an automatic match does: the entry's recording gains the
    MBID and becomes the track of the album, which gets its cover. A re-import keeps
    the decision (not looked up again)."""
    green_light = _queue(client)[0]
    recording_id = green_light["recording"]["id"]
    candidate = green_light["candidates"][1]
    response = _post(client, green_light, {"action": "accept", "candidate_id": candidate["id"]})
    assert response.status_code == 200, response.text
    entry = response.json()
    assert entry["candidates"] == [] and entry["musicbrainz_lookup"] == "accepted"
    assert entry["musicbrainz_lookup_detail"].endswith("on Fragments of the Morning — Area")
    assert entry["recording"]["id"] == recording_id
    recording = session.get_one(Recording, uuid.UUID(recording_id))
    assert recording.mbid == uuid.UUID(AREA_GREEN_LIGHT)
    [track] = session.exec(select(Track).where(Track.recording_id == recording.id)).all()
    assert track.release_group.title == "Fragments of the Morning"
    assert track.release_group.cover_uri is not None
    assert [e["position"] for e in _queue(client)] == [MOVEMENT]

    counts = {model: count(session, model) for model in (ReleaseGroup, Track, Recording)}
    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    row = episode_tracks(session)[GREEN_LIGHT]
    assert row.musicbrainz_lookup is MusicBrainzLookup.accepted
    assert [c.state for c in row.candidates] == [MatchCandidateState.accepted]
    for model, before in counts.items():
        assert count(session, model) == before, model


def test_accept_only_the_mbid(
    client: TestClient, session: Session, imported: Any, mb: MockMusicBrainz
) -> None:
    green_light = _queue(client)[0]
    candidate = green_light["candidates"][1]
    body = {"action": "accept", "candidate_id": candidate["id"], "album": False}
    entry = _post(client, green_light, body).json()
    assert entry["musicbrainz_lookup_detail"].endswith("only the MBID")
    recording = session.get_one(Recording, uuid.UUID(green_light["recording"]["id"]))
    assert recording.mbid == uuid.UUID(AREA_GREEN_LIGHT)
    assert not session.exec(select(Track).where(Track.recording_id == recording.id)).all()
    # A decided candidate cannot be accepted again.
    response = _post(client, green_light, {"action": "accept", "candidate_id": candidate["id"]})
    assert response.status_code == 422


def test_reject_keeps_them_from_coming_back(
    client: TestClient, session: Session, imported: dict[str, Any], run_nts: Any
) -> None:
    """None of these: the entry leaves the queue, and importing the episode again keeps
    the decision (the entry stays dismissed)."""
    green_light, _ = _queue(client)
    response = _post(client, green_light, {"action": "reject"})
    assert response.status_code == 200, response.text
    assert response.json()["musicbrainz_lookup"] == "dismissed"
    assert [e["position"] for e in _queue(client)] == [MOVEMENT]

    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    row = episode_tracks(session)[GREEN_LIGHT]
    assert row.musicbrainz_lookup is MusicBrainzLookup.dismissed
    assert {c.state for c in row.candidates} == {MatchCandidateState.rejected}
    assert _queue(client) == []  # Movement's open ones dropped
    assert row.musicbrainz_lookup_detail.startswith("2 candidate(s) dismissed by hand")


def test_search_offers_more(client: TestClient, imported: Any, mb: MockMusicBrainz) -> None:
    """A search's hits become the first candidates, scored against the station's text;
    a later search replaces them."""
    movement = _queue(client)[1]
    before = [c["id"] for c in movement["candidates"]]
    response = _post(client, movement, {"action": "search", "query": "movement 1 promises"})
    assert response.status_code == 200, response.text
    candidates = response.json()["candidates"]
    searched = [c for c in candidates if c["reason"] == "searched"]
    assert searched and candidates[: len(searched)] == searched
    assert all(c["found_by"] == "search: movement 1 promises" for c in searched)
    scores = [c["score"] for c in searched]
    assert scores == sorted(scores, reverse=True)
    # The lookup's candidates follow (those the search found again are among its hits).
    assert {c["id"] for c in candidates} >= set(before) - {c["id"] for c in searched}
    query = mb.requests[-1].url.params["query"]
    assert query == "movement 1 promises"
    again = _post(client, movement, {"action": "search", "query": "salt echoes"}).json()
    assert [c for c in again["candidates"] if c["reason"] == "searched"] == []
    assert _post(client, movement, {"action": "search", "query": " "}).status_code == 422


def test_accept_a_library_recording(client: TestClient, session: Session) -> None:
    """A candidate can be a library recording: accepting re-points the entry to it (the
    radio-only recording it had goes)."""
    popol = make_artist(client, "Popol Vuh")
    album_recording = make_recording(client, popol, "Ah!")
    radio_only = make_recording(client, popol, "Ah")
    [entry] = radio_episode(
        session, "ep://audio/song.opus", [("Popol Vuh", "Ah", uuid.UUID(radio_only["id"]), 0, 1)]
    )
    entry.musicbrainz_lookup = MusicBrainzLookup.no_album
    session.add(
        MatchCandidate(
            episode_track_id=entry.id,
            recording_id=uuid.UUID(album_recording["id"]),
            title="Ah!",
            artist_credit="Popol Vuh",
            reason="ambiguous",
        )
    )
    session.commit()
    [queued] = _queue(client)
    candidate = queued["candidates"][0]
    response = _post(client, queued, {"action": "accept", "candidate_id": candidate["id"]})
    assert response.status_code == 200, response.text
    assert response.json()["recording"]["id"] == album_recording["id"]
    session.expire_all()
    row = session.get_one(RadioEpisodeTrack, entry.id)
    assert row.recording_id == uuid.UUID(album_recording["id"])
    assert session.get(Recording, uuid.UUID(radio_only["id"])) is None
