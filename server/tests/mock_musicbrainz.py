"""A MusicBrainz client that answers from saved responses in ``fixtures/musicbrainz``.

The fixtures are real responses, recorded once (minified):

- ``release_promises``: Floating Points, Pharoah Sanders & The London Symphony
  Orchestra, "Promises" (9 tracks, three-artist credit, ISRCs, genres: recorded again
  with ``inc=genres``, 2026-11-15)
- ``release_big_fun``: Miles Davis, "Big Fun" (2 CDs, a track title that differs from
  its recording title)
- ``url_promises``: the Bandcamp page of "Promises" with its release relations
- lookups of an artist, release group, recording and ISRC, a barcode search, and
  searches for artists ("bjork"), releases and recordings
- ``search_release_promises_tracks``: a release search by title, artist and track count
  (``release:"Promises" AND artist:"Floating Points" AND tracks:"9"``), answering every
  such search mentioning "promises" (but no "edition", like MusicBrainz, which keeps
  editions out of titles); ``search_release_empty`` (no hits) answers the others
- ``search_release_neighborhoods`` (``release:"Neighborhoods" AND artist:"Ernest
  Hood"``, answering release searches mentioning "neighborhoods") and
  ``release_neighborhoods``: Ernest Hood, "Neighborhoods" (8 tracks, digital release)
- ``url_rels_artist_floating_points``, ``url_rels_release_group_promises`` and
  ``url_rels_release_promises``: lookups with ``inc=url-rels`` (2026-11-18), answering
  every ``inc=url-rels`` lookup of these MBIDs (others: 404)
- ``artist_shinichi_atobe``: a lookup with ``inc=aliases`` (2026-11-19) of an artist
  named in Japanese ("跡部進一") with a primary English alias ("Shinichi Atobe")
- ``search_recording_empty``: a recording search without hits (``recording:"salt
  echoes" AND artist:"aedis"``), answering recording searches that do not mention
  "movement"
- ``browse_releases_movement_1``: the releases of the recording "Movement 1"
  (``release?recording=``): "Promises" (``release_promises`` without tracks) and a
  made-up, older compilation; browsing another recording's releases is a 404

Radio tracklist entries (``ep.importers.radio_albums``; recorded 2026-12-02, searches
with ``limit=25``, browses with ``inc=release-groups+artist-credits``), each answering
exactly its query (``SEARCHES``), its recording (``BROWSE_RELEASES``) or its release:

- Area, "Green Light" (played 239 s): two recordings of 225 s and 226.6 s, the first
  only on a compilation (``browse_releases_area_green_light_compilation``), the
  second on the album "Fragments of the Morning" (``browse_releases_area_green_light``,
  ``release_fragments_of_the_morning``)
- Two Lone Swordsmen, "Still My World": only "Still My World (Continuous mix)", 2167 s
- Joni Mitchell, "All I Want": 15 hits, the first ones bootleg and live recordings
  (and one on "Blue" of unknown status), the recording on the album "Blue" the 9th
  (``browse_releases_all_i_want``, ``release_blue``)
"""

import json
from pathlib import Path

import httpx2

from ep.metadata.musicbrainz import PATIENT, MusicBrainz, RateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "musicbrainz"

PROMISES_RELEASE = "f27dba9d-a46e-4f41-80ac-8e43d27e1152"
PROMISES_RELEASE_GROUP = "970f689d-1778-4953-b3ed-48d057625724"
PROMISES_BANDCAMP = "https://floatingpoints.bandcamp.com/album/promises"
BIG_FUN_RELEASE = "a6549c4e-6b9a-4bfa-8786-15705082a136"
NEIGHBORHOODS_RELEASE = "811e5e0f-2d45-4917-b637-ee9108d7d561"
FLOATING_POINTS = "69d9c5ba-7bba-4cb7-ab32-8ccc48ad4f97"
SHINICHI_ATOBE = "5d456d0f-9d7f-4fd4-8a03-66b0d01d5b0f"
MOVEMENT_1 = "7a98380f-91e0-4ba4-8fcb-ded1dc0c8525"
MOVEMENT_1_ISRC = "USLB12010001"
# Radio tracklist entries.
AREA_GREEN_LIGHT = "3b657f64-a07f-4dc6-b844-298e8891fe6e"
AREA_GREEN_LIGHT_COMPILATION = "1eb3fead-805f-4421-b0c0-7249a4525e1b"
FRAGMENTS_OF_THE_MORNING = "dfde6d66-1214-3727-90f9-354702111dab"
ALL_I_WANT = "f085a8df-24f6-4120-852a-5ad0d6ddb80d"
BLUE = "008a8b2e-3b20-3d77-999b-4f27378bf868"

LOOKUPS = {
    f"/ws/2/release/{PROMISES_RELEASE}": "release_promises",
    f"/ws/2/release/{BIG_FUN_RELEASE}": "release_big_fun",
    f"/ws/2/release/{NEIGHBORHOODS_RELEASE}": "release_neighborhoods",
    f"/ws/2/release/{FRAGMENTS_OF_THE_MORNING}": "release_fragments_of_the_morning",
    f"/ws/2/release/{BLUE}": "release_blue",
    f"/ws/2/artist/{FLOATING_POINTS}": "artist_floating_points",
    f"/ws/2/artist/{SHINICHI_ATOBE}": "artist_shinichi_atobe",
    f"/ws/2/release-group/{PROMISES_RELEASE_GROUP}": "release_group_promises",
    f"/ws/2/recording/{MOVEMENT_1}": "recording_movement_1",
    f"/ws/2/isrc/{MOVEMENT_1_ISRC}": "isrc_movement_1",
    "/ws/2/artist": "search_artist_bjork",
}

# Releases by recording (``release?recording=``).
BROWSE_RELEASES = {
    MOVEMENT_1: "browse_releases_movement_1",
    AREA_GREEN_LIGHT: "browse_releases_area_green_light",
    AREA_GREEN_LIGHT_COMPILATION: "browse_releases_area_green_light_compilation",
    ALL_I_WANT: "browse_releases_all_i_want",
}

# Searches answered by their exact query: (path, query) -> fixture.
SEARCHES = {
    (
        "/ws/2/recording",
        'recording:"Green Light" AND artist:"Area"',
    ): "search_recording_area_green_light",
    (
        "/ws/2/recording",
        'recording:"Still My World" AND artist:"Two Lone Swordsmen"',
    ): "search_recording_still_my_world",
    (
        "/ws/2/recording",
        'recording:"All I Want" AND artist:"Joni Mitchell"',
    ): "search_recording_all_i_want",
}

NOT_FOUND = {
    "error": "Not Found",
    "help": "For usage, please see: https://musicbrainz.org/development/mmd",
}


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def atobe_promises() -> bytes:
    """``release_promises`` with Shinichi Atobe, by his MusicBrainz name "跡部進一" (as
    in a release's credits: no aliases), in place of Floating Points."""
    text = fixture("release_promises").decode()
    for old, new in (
        (FLOATING_POINTS, SHINICHI_ATOBE),
        ('"name":"Floating Points"', '"name":"跡部進一"'),
        ('"sort-name":"Floating Points"', '"sort-name":"Atobe, Shinichi"'),
    ):
        text = text.replace(old, new)
    return text.encode()


URL_RELS = {
    f"/ws/2/artist/{FLOATING_POINTS}": "url_rels_artist_floating_points",
    f"/ws/2/release-group/{PROMISES_RELEASE_GROUP}": "url_rels_release_group_promises",
    f"/ws/2/release/{PROMISES_RELEASE}": "url_rels_release_promises",
}


def fixture_name(request: httpx2.Request) -> str | None:
    path, params = request.url.path, request.url.params
    if params.get("inc") == "url-rels":
        return URL_RELS.get(path)
    if (name := SEARCHES.get((path, params.get("query", "")))) is not None:
        return name
    if path == "/ws/2/url":
        return "url_promises" if params.get("resource") == PROMISES_BANDCAMP else None
    if path == "/ws/2/recording":
        query = params["query"].lower()
        return "search_recording_movement" if "movement" in query else "search_recording_empty"
    if path == "/ws/2/release" and "recording" in params:
        return BROWSE_RELEASES.get(params["recording"])
    if path == "/ws/2/release":
        query = params["query"]
        if "neighborhoods" in query.lower():
            return "search_release_neighborhoods"
        if "barcode:" in query:
            return "barcode_promises"
        if "tracks:" in query:  # the folder importer's search
            return (
                "search_release_promises_tracks"
                if "promises" in query.lower() and "edition" not in query.lower()
                else ("search_release_empty")
            )
        return "search_release_promises"
    return LOOKUPS.get(path)


class NoWaitLimiter(RateLimiter):
    """A limiter that never sleeps: ``pauses`` records the pauses asked for (retry
    waits, Retry-After)."""

    def __init__(self) -> None:
        super().__init__(0)
        self.pauses: list[float] = []

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)


class MockMusicBrainz(MusicBrainz):
    """Serves the fixtures, and the Cover Art Archive images in ``covers`` (by URL; 404
    for others); ``requests`` records what was asked. Retries as an import job's client
    does (``PATIENT``), without sleeping (``limiter.pauses``)."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.covers: dict[str, bytes] = {}
        self.limiter = NoWaitLimiter()
        super().__init__(
            transport=httpx2.MockTransport(self._handle), limiter=self.limiter, retry=PATIENT
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if (cover := self.covers.get(str(request.url))) is not None:
            return httpx2.Response(200, content=cover)
        if (name := fixture_name(request)) is None:
            return httpx2.Response(404, content=json.dumps(NOT_FOUND))
        return httpx2.Response(200, content=fixture(name))
