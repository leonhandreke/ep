"""How popular recordings and releases are: what decides between candidates that
nothing else tells apart (a song's recordings, the releases of a release group).

- Recordings: how many people listened to them (ListenBrainz,
  ``Popularity.recording_listeners``).
- Releases of one release group: ``Popularity.release_scores`` combines how many people
  listened to each (ListenBrainz) and how many Discogs users have it in their collection
  (``ep.metadata.discogs``, only for releases MusicBrainz links to a Discogs release:
  ``MBRelease.relations``; Discogs is never searched). Each source's counts become each
  release's share of that source's total over the candidates; the score is the average
  of the shares of the sources that know any of them. Shares make the two scales
  comparable, and each source's bias is evened out by the other: ListenBrainz puts
  nearly all listens on the one release its mapping picks (Third Ear Band's "Alchemy":
  1,051 listeners on the 1988 CD, none on the 1969 LP), Discogs favours records
  collectors keep (721 have the LP, 131 the CD).

Answers are kept for the ``Popularity``'s life (a job, a request); Discogs' also in a
``SharedCache`` for a day (``WORKER_CACHE``: the worker's jobs share it). A source that
fails is reported once (``report``) and not asked again by this ``Popularity``: callers
then order as they would without it. ``NO_POPULARITY`` asks nobody.
"""

import logging
import time
import uuid
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from typing import Protocol

from ep.metadata.discogs import (
    Discogs,
    DiscogsError,
    DiscogsNotFound,
    DiscogsRelease,
    release_id,
)
from ep.metadata.listenbrainz import MAX_RECORDINGS, ListenBrainz, ListenBrainzError
from ep.metadata.musicbrainz import MBRelease
from ep.settings import Settings

logger = logging.getLogger(__name__)

# How long Discogs' answers are kept (collection counts change slowly).
CACHE_SECONDS = 24 * 60 * 60
# Discogs releases looked up one by one for a group, at most (those not in the versions
# of the master of the first one).
MAX_SINGLE_RELEASES = 10


class SharedCache:
    """Discogs answers by key, each kept for ``seconds``."""

    def __init__(self, seconds: float = CACHE_SECONDS) -> None:
        self.seconds = seconds
        self._entries: dict[tuple[str, int], tuple[float, object]] = {}

    def get(self, key: tuple[str, int]) -> object | None:
        entry = self._entries.get(key)
        if entry is None or time.monotonic() - entry[0] > self.seconds:
            return None
        return entry[1]

    def put(self, key: tuple[str, int], value: object) -> None:
        self._entries[key] = (time.monotonic(), value)

    def clear(self) -> None:
        self._entries.clear()


WORKER_CACHE = SharedCache()
# What the cache keeps for a Discogs release that is gone (a 404).
_GONE = object()


def discogs_ids(release: MBRelease) -> list[int]:
    """The Discogs releases MusicBrainz links the release to (current links only)."""
    return [
        id
        for relation in release.relations or []
        if relation.type == "discogs" and not relation.ended and relation.url is not None
        if (id := release_id(relation.url.resource)) is not None
    ]


class Popularity:
    def __init__(
        self,
        listenbrainz: ListenBrainz | None,
        discogs: Discogs | None = None,
        cache: SharedCache | None = None,
        report: Callable[[str], None] | None = None,
    ) -> None:
        self.listenbrainz = listenbrainz
        self.discogs = discogs
        self.cache = cache if cache is not None else SharedCache()
        # Told once of each source that failed (also logged).
        self.report = report
        self._recordings: dict[uuid.UUID, int] = {}
        self._releases: dict[uuid.UUID, int] = {}
        self._failed: set[str] = set()

    @property
    def enabled(self) -> bool:
        return self.listenbrainz is not None or self.discogs is not None

    def _fail(self, source: str, error: Exception) -> None:
        self._failed.add(source)
        message = f"{source} not answering, ordered without it: {error}"
        logger.warning("%s", message)
        if self.report is not None:
            self.report(message)

    def _listenbrainz(
        self, kind: str, mbids: Iterable[uuid.UUID], known: dict[uuid.UUID, int]
    ) -> dict[uuid.UUID, int] | None:
        wanted = list(dict.fromkeys(mbids))
        if self.listenbrainz is None or "ListenBrainz" in self._failed:
            return None
        missing = [mbid for mbid in wanted if mbid not in known]
        try:
            for start in range(0, len(missing), MAX_RECORDINGS):
                chunk = missing[start : start + MAX_RECORDINGS]
                if kind == "recording":
                    found = self.listenbrainz.recording_popularity(chunk)
                else:
                    found = self.listenbrainz.release_popularity(chunk)
                for mbid in chunk:
                    counted = found.get(mbid)
                    known[mbid] = (counted.total_user_count or 0) if counted else 0
        except ListenBrainzError as e:
            self._fail("ListenBrainz", e)
            return None
        return {mbid: known[mbid] for mbid in wanted}

    def recording_listeners(self, mbids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int] | None:
        """How many people listened to each recording (0: nobody); None if ListenBrainz
        is off or did not answer. One request for all that are not known yet."""
        return self._listenbrainz("recording", mbids, self._recordings)

    def release_listeners(self, mbids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int] | None:
        """``recording_listeners`` for releases."""
        return self._listenbrainz("release", mbids, self._releases)

    def release_scores(self, releases: Sequence[MBRelease]) -> dict[uuid.UUID, float]:
        """Each release's combined score (0 to 1, see the module docstring), among these
        (meant: the releases of one release group); empty if no source knows any."""
        shares: list[dict[uuid.UUID, int]] = []
        if len(releases) < 2:
            return {}
        if (listeners := self.release_listeners(r.id for r in releases)) is not None:
            shares.append(listeners)
        if (haves := self.discogs_haves(releases)) is not None:
            shares.append(haves)
        scores: dict[uuid.UUID, float] = {release.id: 0.0 for release in releases}
        sources = 0
        for counts in shares:
            total = sum(counts.get(release.id, 0) for release in releases)
            if total <= 0:
                continue
            sources += 1
            for release in releases:
                scores[release.id] += counts.get(release.id, 0) / total
        if not sources:
            return {}
        return {mbid: score / sources for mbid, score in scores.items()}

    def discogs_haves(self, releases: Sequence[MBRelease]) -> dict[uuid.UUID, int] | None:
        """How many Discogs users have each release (by its MusicBrainz link; several:
        the most); None if Discogs is off, did not answer, or none is linked. The
        versions of the master of the first linked release Discogs has, then the others
        linked one by one (at most ``MAX_SINGLE_RELEASES``). A linked release Discogs
        no longer has (a 404: deleted, merged) counts as nobody's."""
        if self.discogs is None or "Discogs" in self._failed:
            return None
        links = {release.id: ids for release in releases if (ids := discogs_ids(release))}
        if not links:
            return None
        wanted = sorted({id for ids in links.values() for id in ids})
        try:
            counts: dict[int, int] = {}
            for id in wanted:  # the master of the first that Discogs has
                found = self._discogs_release(id)
                counts[id] = found.community.have if found is not None else 0
                if found is not None:
                    if found.master_id:
                        counts |= self._master(found.master_id)
                    break
            for id in [id for id in wanted if id not in counts][:MAX_SINGLE_RELEASES]:
                found = self._discogs_release(id)
                counts[id] = found.community.have if found is not None else 0
        except DiscogsError as e:
            self._fail("Discogs", e)
            return None
        return {mbid: max(counts.get(id, 0) for id in ids) for mbid, ids in links.items()}

    def _discogs_release(self, id: int) -> DiscogsRelease | None:
        """The Discogs release, None if Discogs has none of the ID (deleted, merged)."""
        assert self.discogs is not None
        key = ("release", id)
        cached = self.cache.get(key)
        if isinstance(cached, DiscogsRelease) or cached is _GONE:
            return cached if isinstance(cached, DiscogsRelease) else None
        try:
            release = self.discogs.release(id)
        except DiscogsNotFound:
            self.cache.put(key, _GONE)
            return None
        self.cache.put(key, release)
        return release

    def _master(self, id: int) -> dict[int, int]:
        assert self.discogs is not None
        cached = self.cache.get(("master", id))
        if isinstance(cached, dict):
            return cached
        versions = self.discogs.master_collections(id)
        self.cache.put(("master", id), versions)
        return versions


NO_POPULARITY = Popularity(None)


class _Hit(Protocol):
    @property
    def id(self) -> uuid.UUID: ...
    @property
    def score(self) -> int | None: ...


def by_listeners[H: _Hit](
    hits: Sequence[H],
    listeners: dict[uuid.UUID, int] | None,
    fallback: Callable[[H], int] = lambda _: 0,
) -> list[H]:
    """Search hits most listened to first (``listeners``), else (None: ListenBrainz did
    not answer) by ``fallback`` (largest first); then by MusicBrainz's relevance, then
    as found."""

    def key(item: tuple[int, H]) -> tuple[int, int, int]:
        index, hit = item
        count = listeners.get(hit.id, 0) if listeners is not None else fallback(hit)
        return (-count, -(hit.score or 0), index)

    return [hit for _, hit in sorted(enumerate(hits), key=key)]


@contextmanager
def open_popularity(settings: Settings, cache: SharedCache | None = None) -> Generator[Popularity]:
    """A ``Popularity`` asking ListenBrainz, and Discogs if there is a token."""
    with ListenBrainz() as listenbrainz:
        if settings.discogs_token is None:
            yield Popularity(listenbrainz, None, cache)
            return
        with Discogs(settings.discogs_token) as discogs:
            yield Popularity(listenbrainz, discogs, cache)
