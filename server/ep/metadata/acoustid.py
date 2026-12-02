"""AcoustID web service client: the MusicBrainz recordings of a Chromaprint fingerprint
(``/v2/lookup``, https://acoustid.org/webservice).

A lookup sends the application's API key (``client``; setting ``EP_ACOUSTID_API_KEY``),
the user's key if there is one (``user``; ``EP_ACOUSTID_USER_KEY``: AcoustID announces
it as required for lookups from 2027), ``meta=recordings+releasegroups+compress``, and
one or more fingerprints of the same audio (windows of a radio slice,
``ep.fingerprint``) with its duration in seconds. AcoustID only matches fingerprints of
files whose duration is within ``maxdurationdiff`` seconds of it: the radio slice's
length is only roughly the recording's (talk, crossfades), so lookups allow
``MAX_DURATION_DIFF`` (30 s, the most AcoustID allows; its default is 7). Several
fingerprints go in one ``batch`` request; their results are merged (each AcoustID track
once, with its best score).

Requests are POSTed (fingerprints are long), spaced ``REQUEST_INTERVAL`` apart across the
process (AcoustID allows 3 per second), with an app-name User-Agent. A transient failure
(``429``, a ``5xx``, a timeout or a dropped connection) is retried as
``ep.metadata.web`` retries (``RETRIES``, ``RETRY_BACKOFF * 2**n`` seconds or the
``Retry-After``); still failing, it is ``AcoustIdUnavailable``. An error AcoustID
answers (an invalid key, a missing user key, a bad fingerprint) is ``AcoustIdError``
with its code.
"""

import time
import uuid
from collections.abc import Sequence
from types import TracebackType
from typing import Self

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ep.metadata import web
from ep.metadata.musicbrainz import RateLimiter, retry_after

API_URL = "https://api.acoustid.org/v2/lookup"
META = "recordings releasegroups compress"
# Seconds between two requests (AcoustID: at most 3 per second).
REQUEST_INTERVAL = 0.34
# Seconds the duration sent may differ from a fingerprinted file's (AcoustID: 1-30).
MAX_DURATION_DIFF = 30
TIMEOUT = 30.0
RETRIES = 2
RETRY_BACKOFF = 1.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# AcoustID's error codes (https://acoustid.org/webservice) EP tells apart.
INVALID_API_KEY = 4
USER_KEY_REQUIRED = 21
# How retries wait (tests replace it).
sleep = time.sleep

LIMITER = RateLimiter(REQUEST_INTERVAL)


class AcoustIdError(Exception):
    """AcoustID answered with an error (``code``: AcoustID's error code, if it gave one),
    or in a shape EP does not know."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class AcoustIdUnavailable(AcoustIdError):
    """AcoustID could not be asked for now (busy, a server or network error, still after
    the retries)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class AcoustIdArtist(_Model):
    id: uuid.UUID
    name: str = ""
    joinphrase: str = ""


class AcoustIdReleaseGroup(_Model):
    id: uuid.UUID
    title: str = ""
    # Album, Single, EP, Other, or none.
    type: str | None = None
    # Compilation, Live, Soundtrack, ...
    secondarytypes: list[str] = Field(default_factory=list)
    artists: list[AcoustIdArtist] = Field(default_factory=list)


class AcoustIdRecording(_Model):
    """A MusicBrainz recording linked to an AcoustID track (only ``id`` when AcoustID
    has no metadata for it)."""

    id: uuid.UUID
    title: str | None = None
    # Seconds.
    duration: float | None = None
    artists: list[AcoustIdArtist] = Field(default_factory=list)
    releasegroups: list[AcoustIdReleaseGroup] = Field(default_factory=list)


class AcoustIdResult(_Model):
    """An AcoustID track the fingerprint matches, how well (0-1), and its recordings."""

    id: uuid.UUID
    score: float
    recordings: list[AcoustIdRecording] = Field(default_factory=list)


class _Error(_Model):
    code: int | None = None
    message: str = ""


class _Fingerprint(_Model):
    index: int | None = None
    results: list[AcoustIdResult] = Field(default_factory=list)


class _Response(_Model):
    status: str
    error: _Error | None = None
    results: list[AcoustIdResult] = Field(default_factory=list)
    # Batch requests.
    fingerprints: list[_Fingerprint] = Field(default_factory=list)


class AcoustId:
    """An AcoustID client. Use as a context manager, or call ``close``."""

    def __init__(
        self,
        api_key: str,
        *,
        user_key: str | None = None,
        transport: httpx2.BaseTransport | None = None,
        limiter: RateLimiter = LIMITER,
    ) -> None:
        self._api_key = api_key
        self._user_key = user_key
        self._limiter = limiter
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

    def lookup(self, fingerprints: Sequence[str], duration_s: int) -> list[AcoustIdResult]:
        """The AcoustID tracks that fingerprints of the same audio match, best score
        first (each once, with its best score); ``duration_s``: the audio's duration."""
        if not fingerprints:
            return []
        form: dict[str, str] = {
            "client": self._api_key,
            "meta": META,
            "maxdurationdiff": str(MAX_DURATION_DIFF),
            "format": "json",
        }
        if self._user_key:
            form["user"] = self._user_key
        batch = len(fingerprints) > 1
        if batch:
            form["batch"] = "1"
            for index, fingerprint in enumerate(fingerprints):
                form[f"duration.{index}"] = str(duration_s)
                form[f"fingerprint.{index}"] = fingerprint
        else:
            form["duration"] = str(duration_s)
            form["fingerprint"] = fingerprints[0]
        response = self._post(form)
        results = (
            [result for fp in response.fingerprints for result in fp.results]
            if batch
            else response.results
        )
        best: dict[uuid.UUID, AcoustIdResult] = {}
        for result in results:
            if result.id not in best or result.score > best[result.id].score:
                best[result.id] = result
        return sorted(best.values(), key=lambda result: -result.score)

    def _post(self, form: dict[str, str]) -> _Response:
        attempt = 0
        while True:
            try:
                return self._attempt(form)
            except AcoustIdUnavailable as e:
                delay = e.retry_after if e.retry_after is not None else RETRY_BACKOFF * 2**attempt
                if attempt >= RETRIES or delay > web.MAX_RETRY_DELAY:
                    raise
                sleep(delay)
                attempt += 1

    def _attempt(self, form: dict[str, str]) -> _Response:
        self._limiter.wait()
        try:
            response = self._http.post(API_URL, data=form)
        except httpx2.TransportError as e:
            raise AcoustIdUnavailable(f"AcoustID request failed: {e}") from e
        except httpx2.HTTPError as e:
            raise AcoustIdError(f"AcoustID request failed: {e}") from e
        if response.status_code in RETRY_STATUSES:
            raise AcoustIdUnavailable(
                f"AcoustID returned {response.status_code}", retry_after(response)
            )
        try:
            body = _Response.model_validate_json(response.content)
        except ValidationError as e:
            raise AcoustIdError(
                f"AcoustID returned {response.status_code}: unexpected response"
            ) from e
        if body.status != "ok" or body.error is not None:
            error = body.error or _Error()
            raise AcoustIdError(
                f"AcoustID error {error.code}: {error.message or response.status_code}",
                error.code,
            )
        return body
