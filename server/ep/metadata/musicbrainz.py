"""MusicBrainz web service client (JSON, ``/ws/2``) and Cover Art Archive covers.

Requests are spaced at least one second apart across the whole process (MusicBrainz
rate limit) and sent with a descriptive User-Agent. Transient failures are retried, with
``tenacity``, as the client's ``RetryPolicy`` says: ``429`` and ``503`` (MusicBrainz's
"rate limited" and "busy"), ``502`` and ``504`` (its proxies), and network errors
(timeouts, dropped connections). Each retry waits the response's ``Retry-After``
(seconds or an HTTP date), else ``backoff * 2**attempt`` with jitter (half to all of
it); the wait, and any ``Retry-After``, pauses the whole process's limiter
(``RateLimiter.pause``), so other requests back off too instead of running into the
limit. ``INTERACTIVE`` (the default, for API endpoints the app waits on: searches,
lookups) retries up to six times within about ten seconds of waiting: MusicBrainz's
search, when busy, sheds a share of requests (often half) with ``503`` and
``Retry-After: 1``, which a few one-second retries ride out; ``PATIENT`` (import jobs,
scripts) rides out a busy spell of up to ten minutes. A request that would have to
wait out a pause longer than its policy's ``max_delay`` gives up at once, without being
sent: an API request does not hang behind an import's long backoff. A failure that is
worth trying again later (the retries ran out, a server error, the network, a pause) is
``MusicBrainzUnavailable``.
Once a ``PATIENT`` request ran out of retries, the process's next requests (of any
client sharing the limiter: the next jobs' too, ``RateLimiter.unavailable``) are sent
once each, without retries, until one gets an answer: while MusicBrainz is down, a job
still tries every lookup and a queue of jobs still runs, without waiting minutes for
each (the worker retries them later, ``ep.jobs.tasks``). Responses are parsed into
Pydantic models that keep only what EP uses.

Usage::

    with MusicBrainz() as mb:
        release = mb.get_release(mbid)
        releases = mb.lookup_url("https://artist.bandcamp.com/album/title")

``MusicBrainz``: lookups by MBID, URL (a Bandcamp page resolves to its release), barcode
and ISRC, the releases of a recording, searches (Lucene syntax, ``lucene_query`` builds
one, ``words_query`` one for free text) and Cover Art Archive front covers, as typed
results; ``cover_art_url`` is the URL of a release's or release group's front cover.
The limiter (``LIMITER``) is per process: the ``api`` and ``worker`` processes each
have one. The User-Agent is ``EP/<version> ( <contact email> )`` (MusicBrainz asks for
contact details). ``get_release`` fails rather than return a partial track list.
"""

import email.utils
import random
import re
import threading
import time
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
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
RETRY_STATUSES = frozenset({429, 502, 503, 504})
# A longer Retry-After is taken as this (the limiter is paused for the whole process).
MAX_RETRY_AFTER = 600.0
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
RELEASE_INCLUDES = (
    "recordings",
    "artist-credits",
    "release-groups",
    "isrcs",
    "genres",
    # The works of the tracks' recordings (``MBRecording.relations``).
    "recording-level-rels",
    "work-rels",
)


class MusicBrainzError(Exception):
    """MusicBrainz could not be reached or returned an unexpected response."""


class MusicBrainzNotFound(MusicBrainzError):
    """The entity does not exist in MusicBrainz."""


class MusicBrainzUnavailable(MusicBrainzError):
    """MusicBrainz could not be asked for now (busy, a server or network error, the
    retries ran out): asking again later may work."""


@dataclass(frozen=True)
class RetryPolicy:
    """How a request rides out transient failures: it waits ``backoff * 2**n`` seconds
    with jitter (or the response's ``Retry-After``), each wait at most ``max_delay``,
    and gives up after ``max_retries`` retries or ``max_wait`` seconds of waiting in
    all. A ``Retry-After`` longer than ``max_delay`` ends the retries at once (it still
    pauses the limiter), and so does a limiter pause that ends later than ``max_delay``
    from now (the request is not sent)."""

    max_retries: int
    backoff: float
    max_delay: float
    max_wait: float
    # Running out of retries means MusicBrainz is down: the process's next requests are
    # sent once each until one is answered (``RateLimiter.unavailable``).
    marks_down: bool = False


# API endpoints, which the app waits on: about ten seconds of waiting at most. Six
# retries: a busy search sheds about half the requests (503, Retry-After: 1), so
# three still failed one search in twenty.
INTERACTIVE = RetryPolicy(max_retries=6, backoff=1.0, max_delay=5.0, max_wait=10.0)
# Import jobs and scripts: ride out a busy spell of up to ten minutes (MusicBrainz
# answers 503 "currently busy" for minutes at a time when it is overloaded).
PATIENT = RetryPolicy(max_retries=20, backoff=2.0, max_delay=120.0, max_wait=600.0, marks_down=True)


class _Transient(Exception):
    """A response worth a retry (``RETRY_STATUSES``)."""

    def __init__(self, response: httpx2.Response) -> None:
        super().__init__(response.status_code)
        self.response = response


def retry_after(response: httpx2.Response) -> float | None:
    """The response's ``Retry-After`` in seconds (given as seconds or as an HTTP date),
    at most ``MAX_RETRY_AFTER``; None without a valid one."""
    value = response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    if value.isdigit():
        seconds = float(value)
    else:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except TypeError, ValueError:
            return None
        if when.tzinfo is None:
            return None
        seconds = max((when - datetime.now(UTC)).total_seconds(), 0.0)
    return min(seconds, MAX_RETRY_AFTER)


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


class MBWork(MBModel):
    id: uuid.UUID
    title: str = ""


class MBWorkRelation(MBModel):
    """A relationship of a recording (``inc=work-rels``): to the work it performs
    ("performance"); relationships to other targets have no ``work``."""

    type: str = ""
    target_type: str = ""
    work: MBWork | None = None


class MBRecording(MBModel):
    id: uuid.UUID
    title: str
    disambiguation: str = ""
    # Milliseconds.
    length: int | None = None
    artist_credit: list[MBArtistCreditPart] = Field(default_factory=list)
    isrcs: list[str] = Field(default_factory=list)
    first_release_date: EmptyIsNone = None
    # Recording searches only: the releases it is on, each with its release group (its
    # types, without dates) and status.
    releases: list[MBRelease] = Field(default_factory=list)
    # Lookups only (``get_recording``, and a release's recordings in ``get_release``):
    # its works.
    relations: list[MBWorkRelation] = Field(default_factory=list)
    score: int | None = None

    @property
    def work_ids(self) -> set[uuid.UUID]:
        """The works it is a recording of (none if not looked up with them)."""
        return {relation.work.id for relation in self.relations if relation.work is not None}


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


class MBUrlTarget(MBModel):
    resource: str


class MBReleaseRelation(MBModel):
    """A relationship of a release; ``url`` for one to a URL (``inc=url-rels``)."""

    type: str
    ended: bool = False
    url: MBUrlTarget | None = None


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
    # Searches only: the number of tracks on all media.
    track_count: int | None = None
    # Lookups only (``inc=genres``).
    genres: list[MBGenre] = Field(default_factory=list)
    score: int | None = None
    # The release's relationships (``inc=url-rels``: to URLs, e.g. its Discogs page);
    # None when not asked for (searches, most lookups).
    relations: list[MBReleaseRelation] | None = None


class MBRelation(MBModel):
    type: str
    target_type: str
    release: MBRelease | None = None


class MBUrl(MBModel):
    id: uuid.UUID
    resource: str
    relations: list[MBRelation] = Field(default_factory=list)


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


def words_query(text: str, fields: Sequence[str]) -> str:
    """A search query for free text: every word in one of ``fields``, in any order.

    ``words_query("sinnerman nina", ["recording", "artist"])`` ->
    ``(recording:"sinnerman" OR artist:"sinnerman") AND (recording:"nina" OR
    artist:"nina")``. Words without a letter or digit (a dash between artist and title)
    are left out; ValueError if none is left.
    """
    terms = []
    for word in text.split():
        if not any(char.isalnum() for char in word):
            continue
        quoted = word.replace("\\", "\\\\").replace('"', '\\"')
        terms.append("(" + " OR ".join(f'{field}:"{quoted}"' for field in fields) + ")")
    if not terms:
        raise ValueError("no words to search for")
    return " AND ".join(terms)


# Rate limiting


class RateLimiterPaused(Exception):
    """``RateLimiter.wait`` would have to wait out a pause longer than it was allowed."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"requests are held back for {seconds:.0f} s more")
        self.seconds = seconds


class RateLimiter:
    """Spaces calls to ``wait`` at least ``interval`` seconds apart, across threads."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._lock = threading.Lock()
        self._next = 0.0
        self._paused_until = 0.0
        # A request gave up as unavailable (``MusicBrainzUnavailable``) and none has
        # been answered since: MusicBrainz clients send requests once each meanwhile.
        self.unavailable = False

    def wait(self, max_pause: float | None = None) -> None:
        """Return when the caller's turn comes: ``interval`` after the turn before, and
        not before a pause ends. With ``max_pause``, raise ``RateLimiterPaused`` instead
        of waiting for a pause that ends later than that from now. Callers sleep
        outside the lock: one waiting out a pause does not hold up another's check."""
        with self._lock:
            now = time.monotonic()
            paused = self._paused_until - now
            if max_pause is not None and paused > max_pause:
                raise RateLimiterPaused(paused)
            turn = max(self._next, now)
            self._next = turn + self.interval
        if turn > now:
            time.sleep(turn - now)

    def pause(self, seconds: float) -> None:
        """No call to ``wait`` returns sooner than ``seconds`` from now (a server's
        "slow down" applies to every request, not only the one that got it)."""
        with self._lock:
            until = time.monotonic() + seconds
            self._paused_until = max(self._paused_until, until)
            self._next = max(self._next, until)


# One limiter per process: the MusicBrainz limit is per client IP, not per connection.
LIMITER = RateLimiter(REQUEST_INTERVAL)


class MusicBrainz:
    """A MusicBrainz client. Use as a context manager, or call ``close``.

    ``retry``: how long requests ride out transient failures (``INTERACTIVE`` for API
    endpoints, ``PATIENT`` for import jobs and scripts; see the module docstring)."""

    def __init__(
        self,
        *,
        transport: httpx2.BaseTransport | None = None,
        limiter: RateLimiter = LIMITER,
        retry: RetryPolicy = INTERACTIVE,
    ) -> None:
        self._http = httpx2.Client(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=TIMEOUT,
            follow_redirects=True,
            transport=transport,
        )
        self._limiter = limiter
        self._policy = retry
        # The wait goes to the shared limiter (``pause``): the next ``wait`` sleeps it.
        self._retrying = tenacity.Retrying(
            stop=self._stop,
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
        """GET ``/ws/2/{path}`` as JSON; raises MusicBrainzNotFound on 404,
        MusicBrainzUnavailable for a failure worth trying again later."""
        url = f"{API_URL}/{path}"
        params = {**params, "fmt": "json"}
        try:
            if self._limiter.unavailable:
                response = self._attempt(url, params)
            else:
                response = self._retrying(self._attempt, url, params)
        except _Transient as e:  # still failing after the last retry
            response = e.response
        except RateLimiterPaused as e:
            raise MusicBrainzUnavailable(f"MusicBrainz is busy: {e}") from e
        except httpx2.HTTPError as e:
            self._gave_up()
            raise MusicBrainzUnavailable(f"MusicBrainz request failed: {e}") from e
        if response.status_code in RETRY_STATUSES:
            self._gave_up()
        if response.status_code in RETRY_STATUSES or response.status_code >= 500:
            raise MusicBrainzUnavailable(
                f"MusicBrainz returned {response.status_code} for {path}: {response.text[:200]}"
            )
        self._limiter.unavailable = False
        if response.status_code == 404:
            raise MusicBrainzNotFound(f"not found in MusicBrainz: {path}")
        if response.status_code != 200:
            raise MusicBrainzError(
                f"MusicBrainz returned {response.status_code} for {path}: {response.text[:200]}"
            )
        return response.content

    def _gave_up(self) -> None:
        """A request ran out of retries: with a patient policy, MusicBrainz is down."""
        if self._policy.marks_down:
            self._limiter.unavailable = True

    def _attempt(self, url: str, params: dict[str, str | int]) -> httpx2.Response:
        """One request after the limiter's wait; raises _Transient for a status worth a
        retry (and httpx2.TransportError for timeouts and dropped connections), after
        pausing the limiter for its Retry-After."""
        self._limiter.wait(max_pause=self._policy.max_delay)
        response = self._http.get(url, params=params)
        if response.status_code in RETRY_STATUSES:
            if (seconds := retry_after(response)) is not None:
                self._limiter.pause(seconds)
            raise _Transient(response)
        return response

    def _retry_delay(self, state: tenacity.RetryCallState) -> float:
        """Seconds to wait after attempt ``state.attempt_number`` (1 for the first)."""
        error = state.outcome.exception() if state.outcome is not None else None
        if isinstance(error, _Transient) and (seconds := retry_after(error.response)) is not None:
            return seconds  # longer than max_delay: ``_stop`` gives up
        backoff = self._policy.backoff * 2 ** (state.attempt_number - 1)
        return min(backoff * random.uniform(0.5, 1.0), self._policy.max_delay)

    def _stop(self, state: tenacity.RetryCallState) -> bool:
        """Whether to give up instead of waiting ``state.upcoming_sleep`` for a retry."""
        policy = self._policy
        return (
            state.attempt_number > policy.max_retries
            or state.upcoming_sleep > policy.max_delay
            or state.idle_for + state.upcoming_sleep > policy.max_wait
        )

    # Lookups by MBID

    def get_artist(self, mbid: uuid.UUID) -> MBArtist:
        """An artist with its aliases."""
        return MBArtist.model_validate_json(self._get(f"artist/{mbid}", inc="aliases"))

    def get_release(self, mbid: uuid.UUID) -> MBRelease:
        """A release with its release group, media, tracks, recordings (with their
        works: ``MBRecording.work_ids``), credits and ISRCs.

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
        """A recording with its artist credit, ISRCs and works."""
        content = self._get(f"recording/{mbid}", inc="artist-credits+isrcs+work-rels")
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
        artist credit and links to URLs (``MBRelease.relations``: Discogs, for
        ``ep.metadata.popularity``), without tracks: use ``get_release`` for those.
        Empty if MusicBrainz does not know the recording."""
        try:
            content = self._get(
                "release",
                recording=str(mbid),
                inc="release-groups+artist-credits+url-rels",
                limit=100,
            )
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
