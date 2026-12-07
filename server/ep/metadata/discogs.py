"""Discogs client: how many Discogs users have a release in their collection.

Used, with ListenBrainz, to choose the release of a release group
(``ep.metadata.popularity``), only for releases MusicBrainz links to Discogs: Discogs is
never searched. A Discogs master (the release group) lists the collection counts of all
its versions (releases) in pages of 100 (``master_collections``), so a group costs one
release lookup (for its master) and a page or a few. Needs a personal access token
(``Settings.discogs_token``): Discogs answers nothing without one, and 60 requests a
minute with one (``LIMITER``: one a second; a 429 pauses a minute and is tried once more).
"""

import re
from types import TracebackType
from typing import Self

import httpx2
from pydantic import BaseModel, Field, ValidationError

from ep.metadata import web
from ep.metadata.musicbrainz import RateLimiter

API_URL = "https://api.discogs.com"
TIMEOUT = 10.0
# Versions a master page lists (Discogs' most).
PAGE_SIZE = 100
# Pages of a master's versions read at most (the largest masters have thousands).
MAX_PAGES = 10
# Seconds Discogs is left alone after a 429 (its limit is per moving minute).
RATE_LIMIT_PAUSE = 60.0
# Shared by every client in the process: 60 requests a minute.
LIMITER = RateLimiter(1.0)

_RELEASE_URL = re.compile(r"^https?://(?:www\.)?discogs\.com/(?:[a-z]{2}/)?release/(\d+)")


class DiscogsError(Exception):
    """Discogs failed (an error status, the network, an unexpected answer)."""


class DiscogsNotFound(DiscogsError):
    """Discogs has no such release or master (deleted, merged): a 404."""


def release_id(url: str) -> int | None:
    """The Discogs release ID of a release page's URL, else None."""
    m = _RELEASE_URL.match(url)
    return int(m.group(1)) if m else None


class _Community(BaseModel):
    have: int = 0


class DiscogsRelease(BaseModel):
    id: int
    # 0 or missing: the release is of no master.
    master_id: int | None = None
    community: _Community = Field(default_factory=_Community)


class _VersionCommunity(BaseModel):
    in_collection: int = 0


class _VersionStats(BaseModel):
    community: _VersionCommunity = Field(default_factory=_VersionCommunity)


class _Version(BaseModel):
    id: int
    stats: _VersionStats = Field(default_factory=_VersionStats)


class _Pagination(BaseModel):
    pages: int = 1


class _Versions(BaseModel):
    pagination: _Pagination = Field(default_factory=_Pagination)
    versions: list[_Version] = Field(default_factory=list)


class Discogs:
    def __init__(
        self,
        token: str,
        transport: httpx2.BaseTransport | None = None,
        limiter: RateLimiter = LIMITER,
    ) -> None:
        self.limiter = limiter
        self._http = httpx2.Client(
            headers={
                "User-Agent": web.USER_AGENT,
                "Accept": "application/json",
                "Authorization": f"Discogs token={token}",
            },
            timeout=TIMEOUT,
            transport=transport,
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
        for attempt in range(2):
            self.limiter.wait()
            try:
                response = self._http.get(f"{API_URL}/{path}", params=params)
            except httpx2.HTTPError as e:
                raise DiscogsError(f"Discogs request failed: {e}") from e
            if response.status_code == 429 and attempt == 0:
                self.limiter.pause(RATE_LIMIT_PAUSE)
                continue
            if response.status_code == 404:
                raise DiscogsNotFound(f"Discogs has no {path}")
            if response.status_code != 200:
                raise DiscogsError(
                    f"Discogs returned {response.status_code} for {path}: {response.text[:200]}"
                )
            return response.content
        raise AssertionError("unreachable")

    def release(self, id: int) -> DiscogsRelease:
        """A release: its master and how many users have it."""
        try:
            return DiscogsRelease.model_validate_json(self._get(f"releases/{id}"))
        except ValidationError as e:
            raise DiscogsError(f"unexpected Discogs answer for release {id}: {e}") from e

    def master_collections(self, master_id: int) -> dict[int, int]:
        """Release ID -> how many users have it, for the master's versions (at most
        ``MAX_PAGES`` pages)."""
        found: dict[int, int] = {}
        page, pages = 1, 1
        while page <= min(pages, MAX_PAGES):
            content = self._get(f"masters/{master_id}/versions", per_page=PAGE_SIZE, page=page)
            try:
                versions = _Versions.model_validate_json(content)
            except ValidationError as e:
                raise DiscogsError(f"unexpected Discogs answer for master {master_id}: {e}") from e
            for version in versions.versions:
                found[version.id] = version.stats.community.in_collection
            pages = versions.pagination.pages
            page += 1
        return found
