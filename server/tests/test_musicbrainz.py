import email.utils
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from ep.metadata.musicbrainz import (
    INTERACTIVE,
    MAX_RETRY_AFTER,
    PATIENT,
    USER_AGENT,
    MBAlias,
    MusicBrainz,
    MusicBrainzError,
    MusicBrainzNotFound,
    MusicBrainzUnavailable,
    RateLimiter,
    RetryPolicy,
    escape_lucene,
    is_latin,
    latin_alias,
    lucene_query,
    normalize_isrc,
    render_artist_credit,
    retry_after,
)
from tests.mock_musicbrainz import (
    BIG_FUN_RELEASE,
    FLOATING_POINTS,
    MOVEMENT_1,
    MOVEMENT_1_ISRC,
    PROMISES_BANDCAMP,
    PROMISES_RELEASE,
    PROMISES_RELEASE_GROUP,
    SHINICHI_ATOBE,
    MockMusicBrainz,
    NoWaitLimiter,
    fixture,
)


@pytest.fixture
def mb() -> MockMusicBrainz:
    return MockMusicBrainz()


def test_artist_lookup_has_aliases(mb: MockMusicBrainz) -> None:
    artist = mb.get_artist(uuid.UUID(SHINICHI_ATOBE))
    assert mb.requests[-1].url.params["inc"] == "aliases"
    assert (artist.name, artist.sort_name) == ("跡部進一", "Atobe, Shinichi")
    assert artist.aliases == [
        MBAlias(name="Shinichi Atobe", sort_name="Atobe, Shinichi", locale="en", primary=True)
    ]


@pytest.mark.parametrize(
    ("text", "latin"),
    [
        ("Björk", True),
        ("Sigur Rós", True),
        ("Ø (Mika Vainio)", True),
        ("!!!", True),
        ("跡部進一", False),
        ("Эдуард Артемьев", False),
        ("DJ 光", False),
    ],
)
def test_is_latin(text: str, latin: bool) -> None:
    assert is_latin(text) is latin


def test_latin_alias() -> None:
    """The primary English alias, else another primary one in Latin script; never one
    that is not primary (a legal name, a search hint) or not in Latin script."""
    legal = MBAlias(name="Hiroto Uyama", locale="en", primary=False)
    japanese = MBAlias(name="宇山寛人", locale="ja", primary=True)
    german = MBAlias(name="Uyama Hiroto", locale="de", primary=True)
    english = MBAlias(name="Hiroto Uyama", locale="en", primary=True)
    assert latin_alias([legal, japanese, german, english]) == english
    assert latin_alias([legal, japanese, german]) == german
    assert latin_alias([legal, japanese]) is None
    assert latin_alias([]) is None


def test_get_release_with_tracks_credits_and_isrcs(mb: MockMusicBrainz) -> None:
    release = mb.get_release(uuid.UUID(PROMISES_RELEASE))
    assert release.title == "Promises"
    assert release.date == "2021-03-26"
    assert release.barcode == "680899009720"
    assert render_artist_credit(release.artist_credit) == (
        "Floating Points, Pharoah Sanders & The London Symphony Orchestra"
    )
    assert release.artist_credit[2].artist.name == "London Symphony Orchestra"
    assert release.artist_credit[2].artist.type == "Orchestra"
    assert release.release_group is not None
    assert str(release.release_group.id) == PROMISES_RELEASE_GROUP
    assert release.release_group.primary_type == "Album"
    [medium] = release.media
    assert medium.position == 1
    assert len(medium.tracks) == 9
    track = medium.tracks[0]
    assert track.position == 1
    assert track.recording.title == "Promises: Movement 1"
    assert track.recording.length == 384151
    assert track.recording.isrcs == [MOVEMENT_1_ISRC]

    [request] = mb.requests
    assert request.url.path == f"/ws/2/release/{PROMISES_RELEASE}"
    assert request.url.params["inc"] == (
        "recordings+artist-credits+release-groups+isrcs+genres+recording-level-rels+work-rels"
    )
    assert request.url.params["fmt"] == "json"
    assert request.headers["User-Agent"] == USER_AGENT


def test_user_agent_has_app_version_and_contact() -> None:
    assert USER_AGENT == "EP/0.1.0 ( leonh@ndreke.de )"


def test_multi_disc_release(mb: MockMusicBrainz) -> None:
    release = mb.get_release(uuid.UUID(BIG_FUN_RELEASE))
    assert [medium.position for medium in release.media] == [1, 2]
    assert [len(medium.tracks) for medium in release.media] == [4, 4]
    assert release.release_group is not None
    assert release.release_group.first_release_date == "1974-04-19"


def test_other_lookups(mb: MockMusicBrainz) -> None:
    artist = mb.get_artist(uuid.UUID(FLOATING_POINTS))
    assert (artist.name, artist.type) == ("Floating Points", "Person")
    release_group = mb.get_release_group(uuid.UUID(PROMISES_RELEASE_GROUP))
    assert release_group.title == "Promises"
    assert len(release_group.artist_credit) == 3
    recording = mb.get_recording(uuid.UUID(MOVEMENT_1))
    assert recording.isrcs == [MOVEMENT_1_ISRC]
    assert [r.title for r in mb.recordings_by_isrc("us-lb1-20-10001")] == ["Promises: Movement 1"]
    assert mb.requests[-1].url.path == f"/ws/2/isrc/{MOVEMENT_1_ISRC}"


def test_lookup_url_resolves_bandcamp_page_to_release(mb: MockMusicBrainz) -> None:
    [release] = mb.lookup_url(PROMISES_BANDCAMP)  # two relations, one release
    assert str(release.id) == PROMISES_RELEASE
    assert mb.requests[0].url.params["inc"] == "release-rels"
    assert mb.lookup_url("https://example.bandcamp.com/album/unknown") == []


def test_barcode_and_searches(mb: MockMusicBrainz) -> None:
    releases = mb.releases_by_barcode("680899009720")
    # A UPC (12 digits) is also written as an EAN-13 with a leading zero.
    assert {r.barcode for r in releases} == {"680899009720", "0680899009720"}
    assert mb.requests[-1].url.params["query"] == 'barcode:"680899009720"'
    artists = mb.search_artists("bjork", limit=3)
    assert artists[0].name == "Björk"
    assert artists[0].score == 100
    assert mb.requests[-1].url.params["limit"] == "3"
    [promises, *_] = mb.search_releases(lucene_query(release="promises"))
    assert promises.title == "Promises"
    recordings = mb.search_recordings(lucene_query(recording="movement 1"))
    assert recordings[0].title == "Movement 1"
    assert recordings[0].artist_credit[1].joinphrase == " feat. "


def test_not_found(mb: MockMusicBrainz) -> None:
    with pytest.raises(MusicBrainzNotFound):
        mb.get_release(uuid.uuid4())
    assert mb.recordings_by_isrc("XX0000000000") == []


def _client(
    *responses: httpx2.Response,
    retry: RetryPolicy = INTERACTIVE,
    limiter: RateLimiter | None = None,
) -> tuple[MusicBrainz, list[httpx2.Request]]:
    """A client answered by ``responses`` in turn (the last one again once they run
    out), with a limiter that never sleeps unless one is given."""
    requests: list[httpx2.Request] = []
    queue = list(responses)

    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    client = MusicBrainz(
        transport=httpx2.MockTransport(handle), limiter=limiter or NoWaitLimiter(), retry=retry
    )
    return client, requests


ARTIST = {"id": FLOATING_POINTS, "name": "Floating Points", "sort-name": "Floating Points"}


def test_retries_on_503() -> None:
    busy = httpx2.Response(503, json={"error": "busy"})
    client, requests = _client(busy, busy, httpx2.Response(200, json=ARTIST))
    assert client.get_artist(uuid.UUID(FLOATING_POINTS)).name == "Floating Points"
    assert len(requests) == 3


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_retries_transient_statuses(status: int) -> None:
    client, requests = _client(httpx2.Response(status), httpx2.Response(200, json=ARTIST))
    assert client.get_artist(uuid.UUID(FLOATING_POINTS)).name == "Floating Points"
    assert len(requests) == 2


def test_retries_network_errors() -> None:
    attempts: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request)
        if len(attempts) < 3:
            raise httpx2.ReadTimeout("The read operation timed out", request=request)
        return httpx2.Response(200, json=ARTIST)

    client = MusicBrainz(transport=httpx2.MockTransport(handle), limiter=NoWaitLimiter())
    assert client.get_artist(uuid.UUID(FLOATING_POINTS)).name == "Floating Points"
    assert len(attempts) == 3


def test_gives_up_after_retries() -> None:
    """One-second Retry-Afters (a busy search) are retried ``max_retries`` times; the
    backoff without one runs into the waiting budget sooner (four or five tries)."""
    shed = httpx2.Response(503, headers={"Retry-After": "1"}, json={"error": "busy"})
    client, requests = _client(shed)
    with pytest.raises(MusicBrainzUnavailable, match="503"):
        client.get_artist(uuid.uuid4())
    assert len(requests) == INTERACTIVE.max_retries + 1

    limiter = NoWaitLimiter()
    client, requests = _client(httpx2.Response(503, json={"error": "busy"}), limiter=limiter)
    with pytest.raises(MusicBrainzUnavailable, match="503"):
        client.get_artist(uuid.uuid4())
    assert len(requests) in (4, 5)
    assert sum(limiter.pauses) <= INTERACTIVE.max_wait


def test_retry_waits_pause_the_whole_limiter() -> None:
    """Retry-After (seconds or a date) or exponential backoff with jitter, applied to the
    shared limiter: every request backs off, not only the one that was told to."""
    limiter = NoWaitLimiter()
    in_30_seconds = email.utils.format_datetime(
        datetime.now(UTC) + timedelta(seconds=30), usegmt=True
    )
    client, _ = _client(
        httpx2.Response(429, headers={"Retry-After": "7"}),
        httpx2.Response(503, headers={"Retry-After": in_30_seconds}),
        httpx2.Response(503),
        httpx2.Response(502),
        httpx2.Response(200, json=ARTIST),
        retry=PATIENT,
        limiter=limiter,
    )
    client.get_artist(uuid.UUID(FLOATING_POINTS))
    # Retry-After pauses the limiter when it comes, and again as the retry's wait.
    assert limiter.pauses[:2] == [7.0, 7.0]
    assert all(28 <= pause <= 30 for pause in limiter.pauses[2:4])
    assert 4.0 <= limiter.pauses[4] <= 8.0 and 8.0 <= limiter.pauses[5] <= 16.0  # tries 3, 4


def test_patient_client_rides_out_a_busy_spell() -> None:
    """An import job's client keeps trying through minutes of 503s, within its budget."""
    limiter = NoWaitLimiter()
    busy = [httpx2.Response(503, json={"error": "busy"})] * 8
    client, requests = _client(
        *busy, httpx2.Response(200, json=ARTIST), retry=PATIENT, limiter=limiter
    )
    assert client.get_artist(uuid.UUID(FLOATING_POINTS)).name == "Floating Points"
    assert len(requests) == 9
    assert 180 <= sum(limiter.pauses) <= PATIENT.max_wait
    assert max(limiter.pauses) <= PATIENT.max_delay

    limiter = NoWaitLimiter()
    client, requests = _client(httpx2.Response(503), retry=PATIENT, limiter=limiter)
    with pytest.raises(MusicBrainzUnavailable):
        client.get_artist(uuid.UUID(FLOATING_POINTS))
    assert PATIENT.max_wait / 2 <= sum(limiter.pauses) <= PATIENT.max_wait


def test_long_retry_after_ends_an_interactive_request() -> None:
    """A Retry-After longer than the policy waits for: no retry, but the limiter is
    paused for it."""
    limiter = NoWaitLimiter()
    client, requests = _client(httpx2.Response(503, headers={"Retry-After": "60"}), limiter=limiter)
    with pytest.raises(MusicBrainzUnavailable, match="503"):
        client.get_artist(uuid.UUID(FLOATING_POINTS))
    assert len(requests) == 1
    assert limiter.pauses == [60.0]


def test_interactive_request_does_not_wait_out_a_long_pause() -> None:
    """An API request fails at once, unsent, while an import's backoff pauses the
    process's limiter for longer than it would wait; an import's request waits."""
    limiter = RateLimiter(0)
    limiter.pause(60)
    client, requests = _client(httpx2.Response(200, json=ARTIST), limiter=limiter)
    with pytest.raises(MusicBrainzUnavailable, match="busy"):
        client.get_artist(uuid.UUID(FLOATING_POINTS))
    assert requests == []

    limiter = RateLimiter(0)
    limiter.pause(0.05)
    client, requests = _client(httpx2.Response(200, json=ARTIST), retry=PATIENT, limiter=limiter)
    assert client.get_artist(uuid.UUID(FLOATING_POINTS)).name == "Floating Points"


def test_after_giving_up_requests_are_tried_once() -> None:
    """Once a patient request ran out of retries, the process's next requests are sent
    once each (a job does not wait minutes per lookup while MusicBrainz is down), until
    one is answered."""
    statuses: list[int] = []
    answers: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        status = statuses.pop(0) if statuses else 503
        answers.append(status)
        return httpx2.Response(status, json=ARTIST if status == 200 else {})

    limiter = NoWaitLimiter()
    transport = httpx2.MockTransport(handle)
    interactive = MusicBrainz(transport=transport, limiter=limiter)
    with pytest.raises(MusicBrainzUnavailable):
        interactive.get_artist(uuid.UUID(FLOATING_POINTS))
    assert not limiter.unavailable  # a short policy giving up says little
    client = MusicBrainz(transport=transport, limiter=limiter, retry=PATIENT)
    with pytest.raises(MusicBrainzUnavailable):
        client.get_artist(uuid.UUID(FLOATING_POINTS))
    answers.clear()
    with pytest.raises(MusicBrainzUnavailable):
        client.get_artist(uuid.UUID(FLOATING_POINTS))
    # Another client of the process (the next job) too.
    other = MusicBrainz(transport=transport, limiter=limiter, retry=PATIENT)
    with pytest.raises(MusicBrainzUnavailable):
        other.get_artist(uuid.UUID(FLOATING_POINTS))
    assert answers == [503, 503]  # once each
    answers.clear()
    statuses[:] = [200, 503, 200]
    client.get_artist(uuid.UUID(FLOATING_POINTS))
    client.get_artist(uuid.UUID(FLOATING_POINTS))  # retried again
    assert answers == [200, 503, 200]


def test_server_errors_are_unavailable() -> None:
    client, requests = _client(httpx2.Response(500, text="oops"))
    with pytest.raises(MusicBrainzUnavailable, match="500"):
        client.get_artist(uuid.uuid4())
    assert len(requests) == 1  # not retried at once: a job is retried later


def test_retry_after() -> None:
    def seconds(value: str) -> float | None:
        return retry_after(httpx2.Response(503, headers={"Retry-After": value}))

    assert seconds("7") == 7.0
    assert seconds("86400") == MAX_RETRY_AFTER
    assert seconds("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0  # past
    assert seconds("soon") is None
    assert retry_after(httpx2.Response(503)) is None


def test_rate_limiter_pause_delays_every_wait() -> None:
    limiter = RateLimiter(0)
    limiter.pause(0.1)
    start = time.monotonic()
    limiter.wait()
    assert time.monotonic() - start >= 0.09
    limiter.pause(0)  # never shortens a pause
    start = time.monotonic()
    limiter.wait()
    assert time.monotonic() - start < 0.05


def test_other_errors_are_not_retried() -> None:
    client, requests = _client(httpx2.Response(400, json={"error": "bad query"}))
    with pytest.raises(MusicBrainzError, match="400") as error:
        client.search_artists("(")
    assert len(requests) == 1
    assert not isinstance(error.value, MusicBrainzUnavailable)


def test_rate_limiter_spaces_requests() -> None:
    limiter = RateLimiter(0.05)
    start = time.monotonic()
    for _ in range(3):
        limiter.wait()
    assert time.monotonic() - start >= 0.1


def test_partial_release_fails() -> None:
    release = json.loads(fixture("release_promises"))
    release["media"][0]["tracks"] = release["media"][0]["tracks"][:5]
    client, _ = _client(httpx2.Response(200, json=release))
    with pytest.raises(MusicBrainzError, match="has 9 tracks, got 5"):
        client.get_release(uuid.UUID(PROMISES_RELEASE))


def test_error_body_is_truncated() -> None:
    client, _ = _client(httpx2.Response(500, text="<html>" + "x" * 10_000))
    with pytest.raises(MusicBrainzError) as error:
        client.get_artist(uuid.uuid4())
    assert len(str(error.value)) < 300


def test_front_cover() -> None:
    image = b"\xff\xd8\xff fake jpeg"
    mbid = uuid.UUID(PROMISES_RELEASE)
    redirect = httpx2.Response(307, headers={"Location": "https://archive.org/cover.jpg"})
    client, requests = _client(redirect, httpx2.Response(200, content=image))
    assert client.front_cover("release", mbid) == image
    assert str(requests[0].url) == f"https://coverartarchive.org/release/{mbid}/front-500"
    client, requests = _client(httpx2.Response(404))
    assert client.front_cover("release-group", mbid, size=None) is None
    assert str(requests[0].url) == f"https://coverartarchive.org/release-group/{mbid}/front"


def test_lucene() -> None:
    assert escape_lucene('AC/DC: "Back" (in) black!') == r"AC\/DC\: \"Back\" \(in\) black\!"
    assert lucene_query("x", recording='Say "Hi"', artist=None, release_group="Y") == (
        r'x AND recording:"Say \"Hi\"" AND releasegroup:"Y"'
    )
    with pytest.raises(ValueError):
        lucene_query(artist=None)


def test_normalize_isrc() -> None:
    assert normalize_isrc(" us-pr3-65-00123 ") == "USPR36500123"


# Live MusicBrainz (opt-in: pytest -m network)


@pytest.mark.network
def test_live_release_and_url_lookup() -> None:
    with MusicBrainz() as mb:
        release = mb.get_release(uuid.UUID(PROMISES_RELEASE))
        assert release.title == "Promises"
        assert sum(len(medium.tracks) for medium in release.media) == 9
        assert PROMISES_RELEASE in {str(r.id) for r in mb.lookup_url(PROMISES_BANDCAMP)}
        assert mb.search_artists("bjork", limit=1)[0].name == "Björk"
        assert [r.id for r in mb.recordings_by_isrc(MOVEMENT_1_ISRC)] == [uuid.UUID(MOVEMENT_1)]


@pytest.mark.network
def test_live_front_cover() -> None:
    with MusicBrainz() as mb:
        cover = mb.front_cover("release-group", uuid.UUID(PROMISES_RELEASE_GROUP), size=250)
    assert cover is not None
    assert cover[:3] == b"\xff\xd8\xff" or cover[:4] == b"\x89PNG"
