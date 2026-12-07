"""ListenBrainz client: how popular recordings are (``POST /1/popularity/recording``).

ListenBrainz (MetaBrainz's listening history, keyed by MusicBrainz IDs) counts the
listens of a recording and the users who listened to it; MusicBrainz has no such
measure. Used to rank track search hits (``GET /musicbrainz/tracks``). No account is
needed. A request is sent once, with a short timeout: the search waits for it and does
without (``ListenBrainzError``) rather than wait long.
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
# The most recording MBIDs one request takes.
MAX_RECORDINGS = 1000


class ListenBrainzError(Exception):
    """ListenBrainz failed (an error status, the network, an unexpected answer)."""


class RecordingPopularity(BaseModel):
    recording_mbid: uuid.UUID
    # Null for a recording nobody listened to (or that ListenBrainz does not know).
    total_listen_count: int | None = None
    total_user_count: int | None = None


_Popularities = TypeAdapter(list[RecordingPopularity])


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

    def recording_popularity(
        self, mbids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, RecordingPopularity]:
        """The popularity of each recording, by MBID (those ListenBrainz answers for)."""
        if not mbids:
            return {}
        if len(mbids) > MAX_RECORDINGS:
            raise ValueError(f"at most {MAX_RECORDINGS} recordings at a time")
        try:
            response = self._http.post(
                f"{API_URL}/popularity/recording",
                json={"recording_mbids": [str(mbid) for mbid in mbids]},
            )
        except httpx2.HTTPError as e:
            raise ListenBrainzError(f"ListenBrainz request failed: {e}") from e
        if response.status_code != 200:
            raise ListenBrainzError(
                f"ListenBrainz returned {response.status_code}: {response.text[:200]}"
            )
        try:
            popularities = _Popularities.validate_json(response.content)
        except ValidationError as e:
            raise ListenBrainzError(f"unexpected ListenBrainz answer: {e}") from e
        return {popularity.recording_mbid: popularity for popularity in popularities}
