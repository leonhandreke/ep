"""ListenBrainz client: how popular recordings and releases are
(``POST /1/popularity/recording``, ``POST /1/popularity/release``).

ListenBrainz (MetaBrainz's listening history, keyed by MusicBrainz IDs) counts the
listens of a recording or release and the users who listened to it; MusicBrainz has no
such measure. Used through ``ep.metadata.popularity``. No account is needed. A request
is sent once, with a short timeout: the caller does without (``ListenBrainzError``)
rather than wait long.
"""

import uuid
from collections.abc import Sequence
from types import TracebackType
from typing import Self

import httpx2
from pydantic import BaseModel, TypeAdapter, ValidationError

from ep.metadata import web

API_URL = "https://api.listenbrainz.org/1"
TIMEOUT = 5.0
# The most MBIDs one request takes.
MAX_RECORDINGS = 1000


class ListenBrainzError(Exception):
    """ListenBrainz failed (an error status, the network, an unexpected answer)."""


class RecordingPopularity(BaseModel):
    recording_mbid: uuid.UUID
    # Null for a recording nobody listened to (or that ListenBrainz does not know).
    total_listen_count: int | None = None
    total_user_count: int | None = None


class ReleasePopularity(BaseModel):
    release_mbid: uuid.UUID
    # Null for a release nobody listened to (or that ListenBrainz does not know).
    total_listen_count: int | None = None
    total_user_count: int | None = None


_Popularities = TypeAdapter(list[RecordingPopularity])
_ReleasePopularities = TypeAdapter(list[ReleasePopularity])


class ListenBrainz:
    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._http = httpx2.Client(
            headers={"User-Agent": web.USER_AGENT, "Accept": "application/json"},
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

    def _post[T](
        self, entity: str, key: str, mbids: Sequence[uuid.UUID], adapter: TypeAdapter[T]
    ) -> T:
        if len(mbids) > MAX_RECORDINGS:
            raise ValueError(f"at most {MAX_RECORDINGS} MBIDs at a time")
        try:
            response = self._http.post(
                f"{API_URL}/popularity/{entity}", json={key: [str(mbid) for mbid in mbids]}
            )
        except httpx2.HTTPError as e:
            raise ListenBrainzError(f"ListenBrainz request failed: {e}") from e
        if response.status_code != 200:
            raise ListenBrainzError(
                f"ListenBrainz returned {response.status_code}: {response.text[:200]}"
            )
        try:
            return adapter.validate_json(response.content)
        except ValidationError as e:
            raise ListenBrainzError(f"unexpected ListenBrainz answer: {e}") from e

    def recording_popularity(
        self, mbids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, RecordingPopularity]:
        """The popularity of each recording, by MBID (those ListenBrainz answers for)."""
        if not mbids:
            return {}
        found = self._post("recording", "recording_mbids", mbids, _Popularities)
        return {popularity.recording_mbid: popularity for popularity in found}

    def release_popularity(self, mbids: Sequence[uuid.UUID]) -> dict[uuid.UUID, ReleasePopularity]:
        """The popularity of each release, by MBID (those ListenBrainz answers for)."""
        if not mbids:
            return {}
        found = self._post("release", "release_mbids", mbids, _ReleasePopularities)
        return {popularity.release_mbid: popularity for popularity in found}
