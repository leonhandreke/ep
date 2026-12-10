import json
import uuid
from collections.abc import Iterator

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, delete, select

from ep.api.deps import get_listenbrainz, get_musicbrainz
from ep.credits import CreditPart, get_or_create_artist_credit
from ep.importers.musicbrainz import (
    RecordingConflict,
    ReleaseConflict,
    import_release,
    propose_recordings,
    voted_genres,
)
from ep.main import app
from ep.matching import Decision, MatchMethod
from ep.metadata.musicbrainz import (
    INTERACTIVE,
    MBArtist,
    MBGenre,
    MBRelease,
    MusicBrainz,
    MusicBrainzError,
    cover_art_url,
)
from ep.models import (
    Artist,
    ArtistCredit,
    ArtistType,
    EntityTag,
    EntityType,
    ExternalId,
    Recording,
    ReleaseGroup,
    ReleaseGroupType,
    Source,
    Tag,
    Track,
)
from tests.fakes import png_bytes
from tests.helpers import make_artist, make_recording, make_release_group, post
from tests.imports import count
from tests.mock_musicbrainz import (
    BIG_FUN_RELEASE,
    FLOATING_POINTS,
    MOVEMENT_1,
    MOVEMENT_1_ISRC,
    PROMISES_RELEASE,
    PROMISES_RELEASE_GROUP,
    PROMISES_US_CD,
    SHINICHI_ATOBE,
    MockListenBrainz,
    MockMusicBrainz,
    NoWaitLimiter,
    atobe_promises,
    fixture,
)


def promises() -> MBRelease:
    return MBRelease.model_validate_json(fixture("release_promises"))


def big_fun() -> MBRelease:
    return MBRelease.model_validate_json(fixture("release_big_fun"))


def test_import_release(session: Session) -> None:
    release_group = import_release(session, promises())

    assert release_group.mbid == uuid.UUID(PROMISES_RELEASE_GROUP)
    assert release_group.release_mbid == uuid.UUID(PROMISES_RELEASE)
    assert release_group.title == "Promises"
    assert release_group.type is ReleaseGroupType.album
    assert release_group.date == "2020-11-24"  # the release group's first release
    assert release_group.barcode == "680899009720"
    credit = release_group.artist_credit
    assert credit.name == "Floating Points, Pharoah Sanders & The London Symphony Orchestra"
    assert [(n.artist.name, n.credited_name, n.join_phrase) for n in credit.names] == [
        ("Floating Points", "Floating Points", ", "),
        ("Pharoah Sanders", "Pharoah Sanders", " & "),
        ("London Symphony Orchestra", "The London Symphony Orchestra", ""),
    ]
    pharoah = credit.names[1].artist
    assert (pharoah.sort_name, pharoah.disambiguation) == (
        "Sanders, Pharoah",
        "US jazz saxophonist",
    )
    assert pharoah.type is ArtistType.person
    assert credit.names[2].artist.type is ArtistType.group  # Orchestra

    tracks = release_group.tracks
    assert [(t.disc, t.position) for t in tracks] == [(1, i) for i in range(1, 10)]
    first = tracks[0].recording
    assert (first.mbid, first.title, first.length_ms) == (
        uuid.UUID(MOVEMENT_1),
        "Promises: Movement 1",
        384151,
    )
    assert first.artist_credit_id == credit.id  # the same credit, shared
    assert tracks[0].title is None
    assert count(session, ArtistCredit) == 1
    isrcs = session.exec(
        select(ExternalId.value).where(
            ExternalId.entity_type == EntityType.recording,
            ExternalId.entity_id == first.id,
            ExternalId.scheme == "isrc",
        )
    ).all()
    assert isrcs == [MOVEMENT_1_ISRC]


def test_import_is_idempotent(session: Session) -> None:
    first = import_release(session, promises())
    counts = [count(session, m) for m in (Artist, ArtistCredit, Recording, Track, ExternalId)]
    again = import_release(session, promises())
    assert again.id == first.id
    assert [count(session, m) for m in (Artist, ArtistCredit, Recording, Track, ExternalId)] == (
        counts
    )


def test_import_reuses_rows_by_mbid_and_keeps_edits(session: Session) -> None:
    artist = Artist(mbid=uuid.UUID(FLOATING_POINTS), name="FP (edited)", sort_name="FP")
    session.add(artist)
    session.flush()
    release_group = import_release(session, promises())
    assert release_group.artist_credit.names[0].artist_id == artist.id
    assert artist.name == "FP (edited)"
    assert release_group.artist_credit.name.startswith("Floating Points, ")  # as credited
    assert count(session, Artist) == 3


def test_import_adds_tracks_to_existing_release_group_without_release(session: Session) -> None:
    import_release(session, promises())
    release_group = session.exec(select(ReleaseGroup)).one()
    release_group.release_mbid = None
    session.delete(release_group.tracks[0])
    session.flush()
    session.expire(release_group, ["tracks"])
    again = import_release(session, promises())
    assert again.release_mbid == uuid.UUID(PROMISES_RELEASE)
    assert len(again.tracks) == 9


def test_import_rejects_second_release_of_a_release_group(session: Session) -> None:
    import_release(session, promises())
    other = promises().model_copy(update={"id": uuid.uuid4()})
    with pytest.raises(ReleaseConflict, match="already imported from release"):
        import_release(session, other)


def test_import_multi_disc_release(session: Session) -> None:
    release_group = import_release(session, big_fun())
    assert release_group.date == "1974-04-19"
    assert [(t.disc, t.position) for t in release_group.tracks] == [
        (disc, position) for disc in (1, 2) for position in (1, 2, 3, 4)
    ]
    frog = release_group.tracks[6]
    assert frog.recording.title == "The Little Blue Frog (mst)"
    assert frog.title == "The Little Blue Frog"  # the track title overrides the recording's


def loose_recording(session: Session, title: str, artist_name: str) -> Recording:
    """A recording without MBID or track, as a YouTube import leaves it."""
    artist = Artist(name=artist_name, sort_name=artist_name)
    session.add(artist)
    credit = get_or_create_artist_credit(session, [CreditPart(artist, artist_name)])
    recording = Recording(title=title, artist_credit_id=credit.id)
    session.add(recording)
    session.flush()
    return recording


def test_propose_and_attach_loose_recording(session: Session) -> None:
    release = promises()
    loose = loose_recording(session, "Promises - Movement 1", "Floating Points")
    session.add(
        Source(kind="youtube", uri="https://www.youtube.com/watch?v=x", recording_id=loose.id)
    )
    session.add(
        ExternalId(
            entity_type=EntityType.recording, entity_id=loose.id, scheme="youtube", value="x"
        )
    )
    session.flush()

    proposals = propose_recordings(session, release)
    first_track = release.media[0].tracks[0]
    assert set(proposals) == {t.id for t in release.media[0].tracks}
    assert proposals[first_track.id].match is loose
    assert proposals[first_track.id].candidates[0].method is MatchMethod.fuzzy
    # Movement 2 is not auto-matched to the Movement 1 recording.
    assert proposals[release.media[0].tracks[1].id].match is None
    matches = {tid: r.match for tid, r in proposals.items() if r.match}
    assert list(matches) == [first_track.id]

    release_group = import_release(session, release, recordings=matches)
    assert release_group.tracks[0].recording_id == loose.id
    assert loose.mbid == uuid.UUID(MOVEMENT_1)
    assert loose.title == "Promises - Movement 1"  # kept; the track carries MB's title
    assert release_group.tracks[0].title == "Promises: Movement 1"
    assert loose.length_ms == 384151  # filled in: it had none
    assert loose.artist_credit.name == "Floating Points"  # kept
    assert count(session, Recording) == 9
    assert count(session, Source) == 1
    schemes = session.exec(
        select(ExternalId.scheme)
        .where(ExternalId.entity_id == loose.id)
        .order_by(ExternalId.scheme)
    ).all()
    assert schemes == ["isrc", "youtube"]

    # Imported again: every track now matches its recording by MBID.
    again = propose_recordings(session, release)
    assert all(r.candidates[0].method is MatchMethod.mbid for r in again.values())
    assert again[first_track.id].match is loose


def test_import_rejects_conflicting_prematched_recordings(session: Session) -> None:
    release = promises()
    tracks = release.media[0].tracks
    loose = loose_recording(session, "Movement", "Floating Points")
    with pytest.raises(RecordingConflict, match="is given for tracks of"):
        import_release(session, release, recordings={tracks[0].id: loose, tracks[1].id: loose})
    loose.mbid = uuid.uuid4()
    with pytest.raises(RecordingConflict, match="has MBID"):
        import_release(session, release, recordings={tracks[0].id: loose})
    with pytest.raises(ValueError, match="not tracks of release"):
        import_release(session, release, recordings={uuid.uuid4(): loose})
    loose.mbid = None
    session.flush()
    import_release(session, release)
    with pytest.raises(RecordingConflict, match="already in the library"):
        import_release(session, release, recordings={tracks[0].id: loose})


def test_propose_demotes_one_recording_matched_by_two_tracks(session: Session) -> None:
    release = big_fun()
    # Two tracks of different MusicBrainz recordings, both with this ISRC.
    loose = loose_recording(session, "Something", "Miles Davis")
    disc_1 = release.media[0].tracks
    two = [
        t.model_copy(
            update={"recording": t.recording.model_copy(update={"isrcs": ["XX0000000001"]})}
        )
        for t in disc_1[:2]
    ]
    medium = release.media[0].model_copy(update={"tracks": [*two, *disc_1[2:]]})
    release = release.model_copy(update={"media": [medium, release.media[1]]})
    session.add(
        ExternalId(
            entity_type=EntityType.recording,
            entity_id=loose.id,
            scheme="isrc",
            value="XX0000000001",
        )
    )
    session.flush()
    proposals = propose_recordings(session, release)
    for track in two:
        assert proposals[track.id].decision is Decision.needs_review
        assert proposals[track.id].candidates[0].entity is loose


# Endpoints


@pytest.fixture
def lb(client: TestClient) -> Iterator[MockListenBrainz]:
    mock = MockListenBrainz()
    app.dependency_overrides[get_listenbrainz] = lambda: mock
    yield mock
    del app.dependency_overrides[get_listenbrainz]


@pytest.fixture
def mb(client: TestClient, lb: MockListenBrainz) -> Iterator[MockMusicBrainz]:
    mock = MockMusicBrainz()
    app.dependency_overrides[get_musicbrainz] = lambda: mock
    yield mock
    del app.dependency_overrides[get_musicbrainz]


def _shedding_musicbrainz(failures: int | None) -> tuple[MusicBrainz, NoWaitLimiter]:
    """The API's client (``INTERACTIVE``) of a MusicBrainz whose search sheds load as
    when busy (503, Retry-After: 1) for the first ``failures`` requests (None: for all),
    then answers from the fixtures."""
    fixtures = MockMusicBrainz()
    shed = 0

    def handle(request: httpx2.Request) -> httpx2.Response:
        nonlocal shed
        if failures is None or shed < failures:
            shed += 1
            return httpx2.Response(503, headers={"Retry-After": "1"}, text="busy")
        return fixtures._handle(request)

    limiter = NoWaitLimiter()
    return MusicBrainz(transport=httpx2.MockTransport(handle), limiter=limiter), limiter


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/musicbrainz/search", {"type": "artist", "q": "bjork"}),
        ("/api/musicbrainz/search", {"type": "recording", "q": "movement"}),
        ("/api/musicbrainz/tracks", {"q": "movement 1 pharoah sanders"}),
    ],
)
def test_searches_ride_out_a_busy_musicbrainz(
    client: TestClient, lb: MockListenBrainz, path: str, params: dict[str, str]
) -> None:
    """A search MusicBrainz sheds a few times in a row (more than the three retries of
    before) is retried until answered, within the client's waiting budget; one it keeps
    shedding is a 502 once the retries ran out."""
    musicbrainz, limiter = _shedding_musicbrainz(failures=5)
    app.dependency_overrides[get_musicbrainz] = lambda: musicbrainz
    try:
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        assert response.json()
        assert sum(limiter.pauses) <= 2 * INTERACTIVE.max_wait  # each Retry-After twice

        musicbrainz, limiter = _shedding_musicbrainz(failures=None)
        response = client.get(path, params=params)
        assert response.status_code == 502
        assert "503" in response.json()["detail"]
        assert len(limiter.pauses) == 2 * INTERACTIVE.max_retries + 1  # not more retries
    finally:
        del app.dependency_overrides[get_musicbrainz]


def test_import_endpoint(client: TestClient, mb: MockMusicBrainz) -> None:
    response = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": PROMISES_RELEASE}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["type"], body["mbid"]) == ("release_group", PROMISES_RELEASE_GROUP)
    assert body["link"] == f"[[release_group:{PROMISES_RELEASE_GROUP}|{body['title']}]]"
    assert (
        client.get(f"/api/release-groups/{body['id']}").json()["release_mbid"] == PROMISES_RELEASE
    )
    tracks = client.get(f"/api/release-groups/{body['id']}/tracks").json()
    assert len(tracks) == 9
    recording = tracks[0]["recording"]
    external_ids = client.get(f"/api/recordings/{recording['id']}/external-ids").json()
    assert [(e["scheme"], e["value"]) for e in external_ids] == [("isrc", MOVEMENT_1_ISRC)]
    # The Cover Art Archive has no cover (the mock's 404): none.
    caa = [str(r.url) for r in mb.requests if r.url.host == "coverartarchive.org"]
    assert caa == [
        cover_art_url("release", uuid.UUID(PROMISES_RELEASE)),
        cover_art_url("release-group", uuid.UUID(PROMISES_RELEASE_GROUP)),
    ]
    assert body["cover_url"] is None

    # Imported again once the release group has a cover there: it gets it.
    group_cover = cover_art_url("release-group", uuid.UUID(PROMISES_RELEASE_GROUP))
    mb.covers[group_cover] = png_bytes()
    body = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": PROMISES_RELEASE}
    ).json()
    assert body["cover_url"]
    assert client.get(body["cover_url"]).content == png_bytes()


def test_import_endpoint_errors(client: TestClient, mb: MockMusicBrainz) -> None:
    response = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": str(uuid.uuid4())}
    )
    assert response.status_code == 404
    artist = make_artist(client)
    make_release_group(
        client,
        artist,
        mbid=PROMISES_RELEASE_GROUP,
        release_mbid=str(uuid.uuid4()),
    )
    response = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": PROMISES_RELEASE}
    )
    assert response.status_code == 409
    assert "already imported" in response.json()["detail"]


def test_import_endpoint_conflicting_release_mbid(client: TestClient, mb: MockMusicBrainz) -> None:
    # Another release group (of another MusicBrainz release group) claims this release.
    artist = make_artist(client)
    make_release_group(client, artist, mbid=str(uuid.uuid4()), release_mbid=BIG_FUN_RELEASE)
    response = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": BIG_FUN_RELEASE}
    )
    assert response.status_code == 409
    assert "already imported" in response.json()["detail"]


def test_import_endpoint_attaches_release_group_without_mbid(
    client: TestClient, mb: MockMusicBrainz
) -> None:
    # A release group made by hand for this release: it gains the release group's MBID.
    local = make_release_group(client, make_artist(client), release_mbid=BIG_FUN_RELEASE)
    response = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": BIG_FUN_RELEASE}
    )
    assert response.status_code == 200, response.text
    assert response.json()["id"] == local["id"]
    assert response.json()["mbid"] is not None


def test_musicbrainz_search_endpoint(client: TestClient, mb: MockMusicBrainz) -> None:
    response = client.get("/api/musicbrainz/search", params={"type": "artist", "q": "bjork"})
    assert response.status_code == 200
    assert response.json()[0] == {
        "type": "artist",
        "mbid": "87c5dedd-371d-4a53-9f7f-80522fb7f3cb",
        "title": "Björk",
        "artist_credit": None,
        "disambiguation": "",
        "date": None,
        "score": 100,
        "cover_url": None,
        "release_type": None,
        "country": None,
        "track_count": None,
        "listener_count": None,
        "library_id": None,
    }
    releases = client.get("/api/musicbrainz/search", params={"type": "release", "q": "promises"})
    assert mb.requests[-1].url.params["limit"] == "100"
    # Most listened to first (ListenBrainz), not by MusicBrainz's relevance (the single
    # 100, the others 96).
    assert [(hit["mbid"], hit["listener_count"]) for hit in releases.json()] == [
        (PROMISES_US_CD, 759),
        ("dc0aeb04-1abe-4d81-9d04-91430fde9b5b", 1),
        ("0a81992c-b8d6-43c5-8509-d74fd2846590", 0),
    ]
    hit = releases.json()[2]
    assert hit["artist_credit"].startswith("Floating Points, Pharoah Sanders")
    assert hit["date"] == "2020-11-24"
    group = uuid.UUID(PROMISES_RELEASE_GROUP)
    assert hit["cover_url"] == cover_art_url("release-group", group, 250)
    assert (hit["release_type"], hit["track_count"], hit["library_id"]) == ("Album", 2, None)
    # The library has a release group from the release: the hit says so.
    album = make_release_group(client, make_artist(client), release_mbid=hit["mbid"])
    releases = client.get("/api/musicbrainz/search", params={"type": "release", "q": "promises"})
    assert releases.json()[2]["library_id"] == album["id"]
    recordings = client.get(
        "/api/musicbrainz/search", params={"type": "recording", "q": "movement"}
    )
    assert recordings.json()[0]["title"] == "Movement 1"
    # Plain text: query syntax is escaped.
    client.get("/api/musicbrainz/search", params={"type": "artist", "q": "AC/DC"})
    assert mb.requests[-1].url.params["query"] == r"AC\/DC"


# Hits of the track search "movement 1 pharoah sanders" (``search_recording_words_movement_1``),
# by MusicBrainz's relevance: a cover (100), "Movement 1" on a DJ mix (98), two
# recordings "Promises: Movement 1" (88 each), the second ``MOVEMENT_1``.
KASSA_OVERALL_PROMISES = "39ca8044-6f8e-43f1-b38a-32b28822945b"
MOVEMENT_1_DJ_MIX_HIT = "4ecdd69e-a8bb-4b01-b510-809a1c3abc71"
PROMISES_MOVEMENT_1_OTHER = "37cc6da3-808a-460b-b09e-6f8e49311252"


def test_track_search(client: TestClient, mb: MockMusicBrainz) -> None:
    """Every word in the title, artist or a release title; each hit with the release
    to add it from (a studio album, else the oldest official release), its cover, and
    what the library has."""
    # A dash between artist and title is no word.
    response = client.get("/api/musicbrainz/tracks", params={"q": "movement 1 - pharoah sanders"})
    assert response.status_code == 200, response.text
    assert mb.requests[-1].url.params["query"] == (
        '(recording:"movement" OR artist:"movement" OR release:"movement") AND '
        '(recording:"1" OR artist:"1" OR release:"1") AND '
        '(recording:"pharoah" OR artist:"pharoah" OR release:"pharoah") AND '
        '(recording:"sanders" OR artist:"sanders" OR release:"sanders")'
    )
    hits = {hit["mbid"]: hit for hit in response.json()}
    assert len(hits) == 4
    hit = hits[MOVEMENT_1]
    assert (hit["title"], hit["artist_credit"]) == (
        "Promises: Movement 1",
        "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
    )
    assert (hit["release_count"], hit["library_recording_id"]) == (11, None)
    # Of 9 releases of "Promises" (and two compilations), the most listened to
    # (ListenBrainz: the US CD, 759 listeners; the others 12 at most).
    assert hit["release"] == {
        "mbid": PROMISES_US_CD,
        "title": "Promises",
        "artist_credit": "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
        "date": "2021-03-26",
        "country": "US",
        "release_group_mbid": PROMISES_RELEASE_GROUP,
        "release_type": "Album",
        "track_count": 9,
        "cover_url": cover_art_url("release-group", uuid.UUID(PROMISES_RELEASE_GROUP), 250),
        "library_release_group_id": None,
    }
    # Only on a mixtape (no studio release): that one all the same.
    assert hits[KASSA_OVERALL_PROMISES]["release"]["release_type"] == "Album + Mixtape/Street"

    # The library has "Promises" from another release: that one is the release to add.
    imported = client.post(
        "/api/musicbrainz/import", json={"type": "release", "mbid": PROMISES_RELEASE}
    ).json()
    response = client.get("/api/musicbrainz/tracks", params={"q": "movement 1 pharoah sanders"})
    hit = next(hit for hit in response.json() if hit["mbid"] == MOVEMENT_1)
    assert hit["release"]["mbid"] == PROMISES_RELEASE
    assert hit["release"]["library_release_group_id"] == imported["id"]
    assert hit["library_recording_id"] is not None

    # Nothing to search for: no hits, no request.
    sent = len(mb.requests)
    assert client.get("/api/musicbrainz/tracks", params={"q": " \u2013 "}).json() == []
    assert len(mb.requests) == sent


def test_track_search_ranks_by_listeners(
    client: TestClient, mb: MockMusicBrainz, lb: MockListenBrainz
) -> None:
    """Most listeners first (ListenBrainz), then MusicBrainz's relevance; ListenBrainz
    down: most releases first. The 100 best matches are ranked, ``limit`` returned."""
    params = {"q": "movement 1 pharoah sanders"}
    hits = client.get("/api/musicbrainz/tracks", params=params).json()
    assert mb.requests[-1].url.params["limit"] == "100"
    [asked] = [
        json.loads(request.content)["recording_mbids"]
        for request in lb.requests
        if request.url.path.endswith("/recording")
    ]
    assert len(asked) == 4
    # 595 listeners, 3, then nobody's by relevance (100, 88).
    assert [(hit["mbid"], hit["listener_count"]) for hit in hits] == [
        (MOVEMENT_1, 595),
        (MOVEMENT_1_DJ_MIX_HIT, 3),
        (KASSA_OVERALL_PROMISES, 0),
        (PROMISES_MOVEMENT_1_OTHER, 0),
    ]
    hits = client.get("/api/musicbrainz/tracks", params={**params, "limit": 2}).json()
    assert [hit["mbid"] for hit in hits] == [MOVEMENT_1, MOVEMENT_1_DJ_MIX_HIT]

    lb.down = True
    hits = client.get("/api/musicbrainz/tracks", params=params).json()
    # On 11 releases, then each on one by relevance; no listener counts.
    assert [(hit["mbid"], hit["listener_count"]) for hit in hits] == [
        (MOVEMENT_1, None),
        (KASSA_OVERALL_PROMISES, None),
        (MOVEMENT_1_DJ_MIX_HIT, None),
        (PROMISES_MOVEMENT_1_OTHER, None),
    ]


def release_lookups(mb: MockMusicBrainz) -> int:
    return sum(1 for request in mb.requests if request.url.path.startswith("/ws/2/release/"))


def test_add_playlist_item_from_musicbrainz(client: TestClient, mb: MockMusicBrainz) -> None:
    """The whole release is added (with its cover), the item is its track; added again,
    MusicBrainz is not asked."""
    playlist = post(client, "/api/playlists", {"name": "Night"})
    group_cover = cover_art_url("release-group", uuid.UUID(PROMISES_RELEASE_GROUP))
    mb.covers[group_cover] = png_bytes()
    body = {"recording_mbid": MOVEMENT_1, "release_mbid": PROMISES_RELEASE}
    response = client.post(f"/api/playlists/{playlist['id']}/items/musicbrainz", json=body)
    assert response.status_code == 201, response.text
    [item] = response.json()["items"]
    assert item["kind"] == "recording"
    assert item["title"] == "Promises: Movement 1"
    assert item["recording"]["mbid"] == MOVEMENT_1
    assert item["playback"] is None  # metadata only
    album = item["release_group"]
    assert album["mbid"] == PROMISES_RELEASE_GROUP and album["cover_url"]
    tracks = client.get(f"/api/release-groups/{album['id']}/tracks").json()
    assert len(tracks) == 9
    assert item["track_id"] == tracks[0]["id"]

    lookups = release_lookups(mb)
    response = client.post(
        f"/api/playlists/{playlist['id']}/items/musicbrainz", json={**body, "position": 0}
    )
    assert response.status_code == 201, response.text
    assert [i["track_id"] for i in response.json()["items"]] == [item["track_id"]] * 2
    assert release_lookups(mb) == lookups


def test_add_playlist_item_from_musicbrainz_errors(
    client: TestClient, session: Session, mb: MockMusicBrainz
) -> None:
    playlist = post(client, "/api/playlists", {"name": "Night"})
    url = f"/api/playlists/{playlist['id']}/items/musicbrainz"
    body = {"recording_mbid": MOVEMENT_1, "release_mbid": PROMISES_RELEASE}
    assert (
        client.post(f"/api/playlists/{uuid.uuid4()}/items/musicbrainz", json=body).status_code
        == 404
    )
    response = client.post(url, json={**body, "release_mbid": str(uuid.uuid4())})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "release_mbid"]
    response = client.post(url, json={**body, "recording_mbid": str(uuid.uuid4())})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "recording_mbid"]

    # "Promises" is in the library from another release, without the recording: 409.
    artist = make_artist(client)
    other = str(uuid.uuid4())
    make_release_group(client, artist, mbid=PROMISES_RELEASE_GROUP, release_mbid=other)
    response = client.post(url, json=body)
    assert response.status_code == 409
    assert "already imported" in response.json()["detail"]
    # With the recording (standalone): that one, nothing else added.
    recording = make_recording(client, artist, "Movement 1", mbid=MOVEMENT_1)
    response = client.post(url, json=body)
    assert response.status_code == 201, response.text
    [item] = response.json()["items"]
    assert (item["recording"]["id"], item["track_id"]) == (recording["id"], None)
    assert count(session, Track) == 0


def test_import_release_attaches_confident_artist_matches(session: Session) -> None:
    """A library artist without MBID that clearly is the release's artist gains the MBID;
    an ambiguous name (two candidates) gets a new artist; given artists are used."""
    floating = Artist(name="Floating Points", sort_name="Floating Points")
    pharoahs = [Artist(name="Pharoah Sanders", sort_name="Sanders, Pharoah") for _ in range(2)]
    lso = Artist(name="London Symphony Orchestra", sort_name="London Symphony Orchestra")
    session.add_all([floating, *pharoahs, lso])
    session.flush()
    release = promises()
    lso_mbid = release.artist_credit[2].artist.id
    import_release(session, release, artists={lso_mbid: None})
    assert floating.mbid == release.artist_credit[0].artist.id
    assert [p.mbid for p in pharoahs] == [None, None]
    assert lso.mbid is None  # "a new artist" was asked for
    assert count(session, Artist) == 6


def _tag_names(session: Session, release_group: ReleaseGroup) -> list[str]:
    return sorted(
        session.exec(
            select(Tag.name)
            .join(EntityTag, col(EntityTag.tag_id) == Tag.id)
            .where(EntityTag.entity_id == release_group.id)
        ).all()
    )


def test_genres_become_tags_of_a_new_release_group_only(session: Session) -> None:
    release = promises()
    assert release.release_group is not None
    assert [genre.name for genre in release.release_group.genres][:2] == ["ambient", "electronic"]
    release_group = import_release(session, release, tags=["Jazz", "spiritual jazz"])
    # Release group and release genres with at least a fifth of the top genre's votes
    # (here all: jazz has 5, the others 1 or 2), and the tags given, once each ignoring
    # case.
    expected = [
        "ambient",
        "electronic",
        "instrumental",
        "instrumental jazz",
        "jazz",  # MusicBrainz's spelling came first
        "modern classical",
        "spiritual jazz",
        "third stream",
    ]
    assert _tag_names(session, release_group) == sorted(expected)
    # The user removes one; importing again does not bring it back.
    ambient = session.exec(select(Tag.id).where(Tag.name == "ambient")).one()
    session.exec(delete(EntityTag).where(col(EntityTag.tag_id) == ambient))
    import_release(session, release, tags=["new"])
    assert "ambient" not in _tag_names(session, release_group)
    assert "new" not in _tag_names(session, release_group)


def test_voted_genres() -> None:
    def genres(*votes: tuple[str, int]) -> list[MBGenre]:
        return [MBGenre(name=name, count=count) for name, count in votes]

    # "Abbey Road", 2026-12: 25 votes for rock, one each for trance and house.
    abbey_road = genres(("rock", 25), ("pop rock", 14), ("classic rock", 5), ("trance", 1))
    assert voted_genres(abbey_road) == ["rock", "pop rock", "classic rock"]
    # Exactly a fifth is enough (no float rounding: 3 of 15); few votes keep all genres
    # with as many as the top.
    assert voted_genres(genres(("a", 5), ("b", 1), ("c", 0))) == ["a", "b"]
    assert voted_genres(genres(("a", 15), ("b", 3), ("c", 2))) == ["a", "b"]
    assert voted_genres(genres(("a", 1), ("b", 1))) == ["a", "b"]
    assert voted_genres(genres(("a", 0))) == ["a"]
    assert voted_genres([]) == []


# Artists not named in Latin script


def _atobe(session: Session) -> Artist:
    return session.exec(select(Artist).where(Artist.mbid == uuid.UUID(SHINICHI_ATOBE))).one()


def _alias_lookups(mb: MockMusicBrainz) -> list[str]:
    return [r.url.path for r in mb.requests if r.url.params.get("inc") == "aliases"]


def test_import_release_names_an_artist_by_its_latin_alias(session: Session) -> None:
    """MusicBrainz's "跡部進一" becomes "Shinichi Atobe" (his primary English alias), with
    the MusicBrainz name as original name, credited by the alias: one aliases lookup,
    for him only. Importing again finds him by MBID, asking nothing."""
    mb = MockMusicBrainz()
    release_group = import_release(
        session, MBRelease.model_validate_json(atobe_promises()), musicbrainz=mb
    )
    atobe = _atobe(session)
    assert (atobe.name, atobe.sort_name, atobe.original_name) == (
        "Shinichi Atobe",
        "Atobe, Shinichi",
        "跡部進一",
    )
    assert atobe.original_name_normalized == "跡部進一"
    assert release_group.artist_credit.name.startswith("Shinichi Atobe, Pharoah Sanders")
    assert _alias_lookups(mb) == [f"/ws/2/artist/{SHINICHI_ATOBE}"]
    mb.requests.clear()
    import_release(session, MBRelease.model_validate_json(atobe_promises()), musicbrainz=mb)
    assert count(session, Artist) == 3
    assert mb.requests == []


def test_artist_keeps_its_name_without_aliases(session: Session) -> None:
    """Without a client, or when MusicBrainz cannot answer, the MusicBrainz name stays."""
    import_release(session, MBRelease.model_validate_json(atobe_promises()))
    assert (_atobe(session).name, _atobe(session).original_name) == ("跡部進一", None)


class _Unavailable(MockMusicBrainz):
    def get_artist(self, mbid: uuid.UUID) -> MBArtist:
        raise MusicBrainzError("MusicBrainz request failed")


def test_artist_aliases_lookup_failure_keeps_the_name(session: Session) -> None:
    mb = _Unavailable()
    import_release(session, MBRelease.model_validate_json(atobe_promises()), musicbrainz=mb)
    assert (_atobe(session).name, _atobe(session).original_name) == ("跡部進一", None)


def test_library_artist_found_by_original_name(session: Session) -> None:
    """A library artist named "跡部進一" (from tags, no MBID) is the MusicBrainz artist
    (matched by the original name): it gains the MBID and keeps its name."""
    tagged = Artist(name="跡部進一", sort_name="跡部進一")
    session.add(tagged)
    session.flush()
    import_release(
        session, MBRelease.model_validate_json(atobe_promises()), musicbrainz=MockMusicBrainz()
    )
    assert _atobe(session) is tagged
    assert (tagged.name, tagged.original_name) == ("跡部進一", None)


def test_import_endpoint_names_artist_by_latin_alias(
    client: TestClient, mb: MockMusicBrainz
) -> None:
    """An artist import looks the artist up with its aliases (one request); the artist
    is found by its original name in the list filter and in search."""
    response = client.post(
        "/api/musicbrainz/import", json={"type": "artist", "mbid": SHINICHI_ATOBE}
    )
    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Shinichi Atobe"
    assert [r.url.params.get("inc") for r in mb.requests] == ["aliases"]
    artist = client.get(f"/api/artists/{response.json()['id']}").json()
    assert (artist["name"], artist["original_name"]) == ("Shinichi Atobe", "跡部進一")
    make_release_group(client, artist)  # listed: credited on a release group
    for q in "跡部", "atobe":
        listed = client.get("/api/artists", params={"q": q}).json()
        assert [a["name"] for a in listed] == ["Shinichi Atobe"], q
    hits = client.get("/api/search", params={"q": "跡部進一", "types": "artist"}).json()
    assert [hit["title"] for hit in hits] == ["Shinichi Atobe"]
