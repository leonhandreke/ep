"""MusicBrainz web service client (JSON, ``/ws/2``) and Cover Art Archive covers.

Requests are spaced at least one second apart across the whole process (MusicBrainz
rate limit) and sent with a descriptive User-Agent. Transient failures are retried up
to ``MAX_RETRIES`` times: ``429`` and ``503`` (MusicBrainz's "rate limited"), ``502``
and ``504`` (its proxies), and network errors (timeouts, dropped connections). Each
retry waits ``Retry-After`` seconds if the response says (at most
``MAX_RETRY_DELAY``), else ``RETRY_BACKOFF * 2**attempt`` with jitter (half to all of
it), with ``tenacity``; the wait pauses the whole process's limiter
(``RateLimiter.pause``), so other requests back off too instead of running into the
limit. Responses are parsed into
Pydantic models that keep only what EP uses.

Usage::

    with MusicBrainz() as mb:
        release = mb.get_release(mbid)
        releases = mb.lookup_url("https://artist.bandcamp.com/album/title")

``MusicBrainz``: lookups by MBID, URL (a Bandcamp page resolves to its release), barcode
and ISRC, the releases of a recording, searches (Lucene syntax, ``lucene_query`` builds
one) and Cover Art Archive front covers, as typed results; ``cover_art_url`` is the URL
of a release's or release group's front cover. The limiter (``LIMITER``) is
per process: the ``api`` and
``worker`` processes each have one. The User-Agent is ``EP/<version> ( <contact email> )``
(MusicBrainz asks for contact details). ``get_release`` fails rather than return a
partial track list.
"""

import random
import re
import threading
import time
import unicodedata
import uuid
from importlib.metadata import version
from types import TracebackType
from typing import Annotated, Literal, Self

import httpx2
import tenacity
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

API_URL = "https://musicbrainz.org/ws/2"
COVER_ART_URL = "https://coverartarchive.org"
# MusicBrainz asks for contact details: "App/version ( contact )".
USER_AGENT = f"EP/{version('ep')} ( leonh@ndreke.de )"
# Seconds between two MusicBrainz requests (https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting).
REQUEST_INTERVAL = 1.0
# Retries of a transient failure (see the module docstring): Retry-After seconds (at
# most MAX_RETRY_DELAY), else RETRY_BACKOFF * 2**attempt with jitter.
MAX_RETRIES = 5
RETRY_BACKOFF = 1.0
MAX_RETRY_DELAY = 60.0
RETRY_STATUSES = frozenset({429, 502, 503, 504})
TIMEOUT = 30.0

# Front cover thumbnail widths the Cover Art Archive has (None: the original image).
type CoverArtSize = Literal[250, 500, 1200] | None
_RELEASE_COVER = re.compile(
    re.escape(COVER_ART_URL) + r"/release/(?P<mbid>[0-9a-fA-F-]{36})/front(?P<size>-\d+)?"
)


def cover_art_url(
    entity: Literal["release", "release-group"], mbid: uuid.UUID, size: CoverArtSize = 1200
) -> str:
    """The Cover Art Archive's front cover of a release, or of a release group (the
    front cover of a release the Cover Art Archive picks from the group), ``size``
    pixels wide."""
    return f"{COVER_ART_URL}/{entity}/{mbid}/front" + (f"-{size}" if size else "")


def release_group_cover_url(url: str, release_group_mbid: uuid.UUID) -> str | None:
    """For a ``cover_art_url`` of a release, that of the release group, the same size;
    None for any other URL."""
    if (match := _RELEASE_COVER.fullmatch(url)) is None:
        return None
    return f"{COVER_ART_URL}/release-group/{release_group_mbid}/front{match['size'] or ''}"


def cover_url_release(url: str) -> uuid.UUID | None:
    """The release MBID of a ``cover_art_url`` of a release; None for any other URL."""
    match = _RELEASE_COVER.fullmatch(url)
    return uuid.UUID(match["mbid"]) if match else None


# Includes for a full release lookup: tracks with their recordings, credits and ISRCs,
# and genres (of the release, its release group and recordings).
RELEASE_INCLUDES = ("recordings", "artist-credits", "release-groups", "isrcs", "genres")


class MusicBrainzError(Exception):
    """MusicBrainz could not be reached or returned an unexpected response."""


class MusicBrainzNotFound(MusicBrainzError):
    """The entity does not exist in MusicBrainz."""


class _Transient(Exception):
    """A response worth a retry (``RETRY_STATUSES``)."""

    def __init__(self, response: httpx2.Response) -> None:
        super().__init__(response.status_code)
        self.response = response


# Response models. Field names follow the JSON (kebab-case via the alias generator);
# unknown fields are ignored.


class MBModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=lambda name: name.replace("_", "-"),
        populate_by_name=True,
        frozen=True,
    )


class MBAlias(MBModel):
    name: str
    sort_name: str = ""
    # A language code ("en", "ja") for an alias that is the name in that language.
    locale: str | None = None
    # The alias is the name in its locale (at most one per locale).
    primary: bool | None = None


def is_latin(text: str) -> bool:
    """Whether every letter of ``text`` is Latin ("Björk", "Sigur Rós"; not "跡部進一",
    "Эдуард Артемьев" or "DJ 光")."""
    return all(unicodedata.name(char, "").startswith("LATIN") for char in text if char.isalpha())


def latin_alias(aliases: list[MBAlias]) -> MBAlias | None:
    """The alias to show for an artist whose name is not in Latin script: the primary
    English one ("Shinichi Atobe" for "跡部進一"), else another primary alias in Latin
    script, else None."""
    primary = [alias for alias in aliases if alias.primary and is_latin(alias.name)]
    english = [alias for alias in primary if alias.locale == "en"]
    return next(iter(english or primary), None)


class MBArtist(MBModel):
    id: uuid.UUID
    name: str
    sort_name: str
    disambiguation: str = ""
    # Person, Group, Orchestra, Choir, Character, Other, or unknown.
    type: str | None = None
    # Artist searches and lookups (``get_artist``) only: other names (spellings, search
    # hints, legal names, the name in other languages).
    aliases: list[MBAlias] = Field(default_factory=list)
    # Search results only: relevance 0-100.
    score: int | None = None


class MBArtistCreditPart(MBModel):
    # The name as credited, e.g. "The London Symphony Orchestra".
    name: str
    joinphrase: str = ""
    artist: MBArtist


def render_artist_credit(parts: list[MBArtistCreditPart]) -> str:
    return "".join(part.name + part.joinphrase for part in parts)


class MBGenre(MBModel):
    name: str
    # Votes.
    count: int = 0


# MusicBrainz sends "" for an unknown date or barcode.
EmptyIsNone = Annotated[str | None, BeforeValidator(lambda value: value or None)]


class MBReleaseGroup(MBModel):
    id: uuid.UUID
    title: str
    disambiguation: str = ""
    # Album, Single, EP, Broadcast, Other, or none.
    primary_type: str | None = None
    # Compilation, Live, Remix, Soundtrack, ...
    secondary_types: list[str] = Field(default_factory=list)
    # Partial date YYYY[-MM[-DD]].
    first_release_date: EmptyIsNone = None
    artist_credit: list[MBArtistCreditPart] = Field(default_factory=list)
    # Release lookups only (``inc=genres``).
    genres: list[MBGenre] = Field(default_factory=list)
    score: int | None = None


class MBRecording(MBModel):
    id: uuid.UUID
    title: str
    disambiguation: str = ""
    # Milliseconds.
    length: int | None = None
    artist_credit: list[MBArtistCreditPart] = Field(default_factory=list)
    isrcs: list[str] = Field(default_factory=list)
    first_release_date: EmptyIsNone = None
    score: int | None = None


class MBTrack(MBModel):
    id: uuid.UUID
    # 1-based position on the medium; ``number`` is the printed number ("A1", "3").
    position: int
    number: str = ""
    title: str
    length: int | None = None
    artist_credit: list[MBArtistCreditPart] = Field(default_factory=list)
    recording: MBRecording


class MBMedium(MBModel):
    # 1-based disc number (absent in search results, which list only format and count).
    position: int | None = None
    format: str | None = None
    title: str = ""
    track_count: int = 0
    # Lookups only: the index of the first track in ``tracks`` (0: all of them).
    track_offset: int = 0
    tracks: list[MBTrack] = Field(default_factory=list)


class MBLabelInfo(MBModel):
    catalog_number: EmptyIsNone = None


class MBRelease(MBModel):
    id: uuid.UUID
    title: str
    disambiguation: str = ""
    status: str | None = None
    date: EmptyIsNone = None
    country: str | None = None
    barcode: EmptyIsNone = None
    artist_credit: list[MBArtistCreditPart] = Field(default_factory=list)
    release_group: MBReleaseGroup | None = None
    media: list[MBMedium] = Field(default_factory=list)
    label_info: list[MBLabelInfo] = Field(default_factory=list)
    # Lookups only (``inc=genres``).
    genres: list[MBGenre] = Field(default_factory=list)
    score: int | None = None


class MBRelation(MBModel):
    type: str
    target_type: str
    release: MBRelease | None = None


class MBUrl(MBModel):
    id: uuid.UUID
    resource: str
    relations: list[MBRelation] = Field(default_factory=list)


class MBUrlTarget(MBModel):
    resource: str


class MBUrlRelation(MBModel):
    """A relationship to a URL (``inc=url-rels``): ``wikidata``, ``official homepage``,
    ``free streaming``, ``purchase for download``, ``discogs``, ..."""

    type: str
    # The link is no longer valid (an old homepage, a closed shop).
    ended: bool = False
    url: MBUrlTarget


class _UrlRelations(MBModel):
    relations: list[MBUrlRelation] = Field(default_factory=list)


class _ArtistSearch(MBModel):
    artists: list[MBArtist]


class _ReleaseSearch(MBModel):
    releases: list[MBRelease]


class _RecordingSearch(MBModel):
    recordings: list[MBRecording]


class _IsrcLookup(MBModel):
    recordings: list[MBRecording]


class _ReleaseBrowse(MBModel):
    releases: list[MBRelease]


# Search queries

_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


def escape_lucene(text: str) -> str:
    """Escape Lucene query syntax, so that text is searched for as plain words."""
    return _LUCENE_SPECIAL.sub(r"\\\1", text)


def lucene_query(text: str | None = None, **fields: str | None) -> str:
    """A search query: free ``text`` plus ``field:"value"`` terms, all required.

    ``lucene_query(recording="Sinnerman", artist="Nina Simone")`` ->
    ``recording:"Sinnerman" AND artist:"Nina Simone"``. None values are left out.
    """
    terms = [escape_lucene(text)] if text else []
    for field, value in fields.items():
        if value:
            quoted = value.replace("\\", "\\\\").replace('"', '\\"')
            # Python names for MusicBrainz fields: release_group -> releasegroup.
            terms.append(f'{field.replace("_", "")}:"{quoted}"')
    if not terms:
        raise ValueError("empty search query")
    return " AND ".join(terms)


# Rate limiting


class RateLimiter:
    """Spaces calls to ``wait`` at least ``interval`` seconds apart, across threads."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._next > now:
                time.sleep(self._next - now)
                now = self._next
            self._next = now + self.interval

    def pause(self, seconds: float) -> None:
        """No call to ``wait`` returns sooner than ``seconds`` from now (a server's
        "slow down" applies to every request, not only the one that got it)."""
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)


# One limiter per process: the MusicBrainz limit is per client IP, not per connection.
LIMITER = RateLimiter(REQUEST_INTERVAL)


class MusicBrainz:
    """A MusicBrainz client. Use as a context manager, or call ``close``."""

    def __init__(
        self,
        *,
        transport: httpx2.BaseTransport | None = None,
        limiter: RateLimiter = LIMITER,
        retry_backoff: float = RETRY_BACKOFF,
    ) -> None:
        self._http = httpx2.Client(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=TIMEOUT,
            follow_redirects=True,
            transport=transport,
        )
        self._limiter = limiter
        self._retry_backoff = retry_backoff
        # The wait goes to the shared limiter (``pause``): the next ``wait`` sleeps it.
        self._retrying = tenacity.Retrying(
            stop=tenacity.stop_after_attempt(MAX_RETRIES + 1),
            retry=tenacity.retry_if_exception_type((httpx2.TransportError, _Transient)),
            wait=self._retry_delay,
            sleep=limiter.pause,
            reraise=True,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, **params: str | int) -> bytes:
        """GET ``/ws/2/{path}`` as JSON; raises MusicBrainzNotFound on 404."""
        url = f"{API_URL}/{path}"
        try:
            response = self._retrying(self._attempt, url, {**params, "fmt": "json"})
        except _Transient as e:  # still failing after the last retry
            response = e.response
        except httpx2.HTTPError as e:
            raise MusicBrainzError(f"MusicBrainz request failed: {e}") from e
        if response.status_code == 404:
            raise MusicBrainzNotFound(f"not found in MusicBrainz: {path}")
        if response.status_code != 200:
            raise MusicBrainzError(
                f"MusicBrainz returned {response.status_code} for {path}: {response.text[:200]}"
            )
        return response.content

    def _attempt(self, url: str, params: dict[str, str | int]) -> httpx2.Response:
        """One request after the limiter's wait; raises _Transient for a status worth a
        retry (and httpx2.TransportError for timeouts and dropped connections)."""
        self._limiter.wait()
        response = self._http.get(url, params=params)
        if response.status_code in RETRY_STATUSES:
            raise _Transient(response)
        return response

    def _retry_delay(self, state: tenacity.RetryCallState) -> float:
        """Seconds to wait after attempt ``state.attempt_number`` (1 for the first)."""
        error = state.outcome.exception() if state.outcome is not None else None
        if isinstance(error, _Transient):
            retry_after = error.response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                return min(float(retry_after), MAX_RETRY_DELAY)
        backoff = self._retry_backoff * 2 ** (state.attempt_number - 1)
        return min(backoff * random.uniform(0.5, 1.0), MAX_RETRY_DELAY)

    # Lookups by MBID

    def get_artist(self, mbid: uuid.UUID) -> MBArtist:
        """An artist with its aliases."""
        return MBArtist.model_validate_json(self._get(f"artist/{mbid}", inc="aliases"))

    def get_release(self, mbid: uuid.UUID) -> MBRelease:
        """A release with its release group, media, tracks, recordings, credits and ISRCs.

        A lookup returns every track (checked with a 2551-track release, 2026-11); should
        MusicBrainz ever page them, this fails rather than import a partial release.
        """
        content = self._get(f"release/{mbid}", inc="+".join(RELEASE_INCLUDES))
        release = MBRelease.model_validate_json(content)
        for medium in release.media:
            if medium.track_offset or len(medium.tracks) != medium.track_count:
                raise MusicBrainzError(
                    f"release {mbid}: medium {medium.position} has {medium.track_count} tracks, "
                    f"got {len(medium.tracks)} from offset {medium.track_offset}"
                )
        return release

    def get_release_group(self, mbid: uuid.UUID) -> MBReleaseGroup:
        content = self._get(f"release-group/{mbid}", inc="artist-credits")
        return MBReleaseGroup.model_validate_json(content)

    def get_recording(self, mbid: uuid.UUID) -> MBRecording:
        content = self._get(f"recording/{mbid}", inc="artist-credits+isrcs")
        return MBRecording.model_validate_json(content)

    def get_url_relations(
        self, entity: Literal["artist", "release-group", "release"], mbid: uuid.UUID
    ) -> list[MBUrlRelation]:
        """The entity's relationships to URLs (other relationships are left out)."""
        return _UrlRelations.model_validate_json(
            self._get(f"{entity}/{mbid}", inc="url-rels")
        ).relations

    # Lookups by other identifiers

    def lookup_url(self, url: str) -> list[MBRelease]:
        """Releases linked to a URL (e.g. a Bandcamp album page); empty if MB does not know it.

        The releases carry only basic fields: use ``get_release`` for tracks.
        """
        try:
            content = self._get("url", resource=url, inc="release-rels")
        except MusicBrainzNotFound:
            return []
        relations = MBUrl.model_validate_json(content).relations
        releases = {rel.release.id: rel.release for rel in relations if rel.release}
        return list(releases.values())

    def releases_by_barcode(self, barcode: str) -> list[MBRelease]:
        return self.search_releases(lucene_query(barcode=barcode))

    def recordings_by_isrc(self, isrc: str) -> list[MBRecording]:
        try:
            content = self._get(f"isrc/{normalize_isrc(isrc)}", inc="artist-credits")
        except MusicBrainzNotFound:
            return []
        return _IsrcLookup.model_validate_json(content).recordings

    def releases_of_recording(self, mbid: uuid.UUID) -> list[MBRelease]:
        """The releases a recording is on (up to 100), each with its release group,
        without tracks: use ``get_release`` for those. Empty if MusicBrainz does not
        know the recording."""
        try:
            content = self._get("release", recording=str(mbid), inc="release-groups", limit=100)
        except MusicBrainzNotFound:
            return []
        return _ReleaseBrowse.model_validate_json(content).releases

    # Search (Lucene query syntax; see ``lucene_query``)

    def search_artists(self, query: str, limit: int = 25) -> list[MBArtist]:
        content = self._get("artist", query=query, limit=limit)
        return _ArtistSearch.model_validate_json(content).artists

    def search_releases(self, query: str, limit: int = 25) -> list[MBRelease]:
        content = self._get("release", query=query, limit=limit)
        return _ReleaseSearch.model_validate_json(content).releases

    def search_recordings(self, query: str, limit: int = 25) -> list[MBRecording]:
        content = self._get("recording", query=query, limit=limit)
        return _RecordingSearch.model_validate_json(content).recordings

    # Cover Art Archive (not rate limited like MusicBrainz)

    def front_cover(
        self,
        entity: Literal["release", "release-group"],
        mbid: uuid.UUID,
        size: CoverArtSize = 500,
    ) -> bytes | None:
        """The front cover image (JPEG or PNG) of a release or release group, or None.

        ``size`` is the thumbnail width; None fetches the original image.
        """
        url = cover_art_url(entity, mbid, size)
        try:
            response = self._http.get(url)
        except httpx2.HTTPError as e:
            raise MusicBrainzError(f"Cover Art Archive request failed: {e}") from e
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise MusicBrainzError(f"Cover Art Archive returned {response.status_code} for {url}")
        return response.content

    def release_front_cover(self, release: MBRelease, size: CoverArtSize = 1200) -> bytes | None:
        """The front cover of a release, else (it has none) its release group's (that of
        a release the Cover Art Archive picks from the group), as ``fetch_image`` falls
        back for imports; None if neither has one."""
        cover = self.front_cover("release", release.id, size)
        if cover is None and release.release_group is not None:
            cover = self.front_cover("release-group", release.release_group.id, size)
        return cover


def normalize_isrc(isrc: str) -> str:
    """ISRCs are 12 characters; tags often add hyphens or spaces (``US-PR3-65-00123``)."""
    return re.sub(r"[\s-]", "", isrc).upper()
