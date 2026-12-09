"""HTTP for web pages and images other than MusicBrainz (Bandcamp pages, NTS's and
Mixcloud's APIs, cover images; ``post_json`` for a GraphQL query).

Requests carry an app-name User-Agent without contact details (those are for
MusicBrainz only, ``ep.metadata.musicbrainz``). A transient failure (``429``, a ``5xx``,
a timeout or a dropped connection; never a ``4xx`` such as a ``404``) is retried up to
``RETRIES`` times, after ``RETRY_BACKOFF * 2**n`` seconds or the response's
``Retry-After`` (one longer than ``MAX_RETRY_DELAY`` is not waited for); still failing,
it is ``WebUnavailable``.
"""

import time
from collections.abc import Callable
from importlib.metadata import version
from typing import Any

import httpx2

from ep.metadata.musicbrainz import retry_after

USER_AGENT = f"EP/{version('ep')}"
TIMEOUT = 30.0
# Larger responses are refused (a cover image, a web page).
MAX_BYTES = 30 * 1024 * 1024
RETRIES = 2
RETRY_BACKOFF = 1.0
MAX_RETRY_DELAY = 30.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# How retries wait (tests replace it).
sleep = time.sleep


class WebError(Exception):
    """A page or image could not be fetched."""


class WebNotFound(WebError):
    """404 or 410: the page is gone."""


class WebUnavailable(WebError):
    """A server error, a timeout or the network, still after the retries: worth trying
    again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def client(
    transport: httpx2.BaseTransport | None = None, proxy: str | None = None
) -> httpx2.Client:
    """``proxy``: a proxy URL for every request (the relay's, ``ep.relay``)."""
    return httpx2.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
        follow_redirects=True,
        transport=transport,
        proxy=proxy,
    )


def get_bytes(http: httpx2.Client, url: str, retries: int = RETRIES) -> bytes:
    """The body of a 200 response; WebNotFound on 404/410, WebUnavailable for a
    transient failure (after ``retries`` retries), WebError otherwise."""
    return _retried(lambda: _request_bytes(http, "GET", url), retries)


def post_json(http: httpx2.Client, url: str, body: Any, retries: int = RETRIES) -> bytes:
    """The body of a 200 response to a POST of ``body`` as JSON (a GraphQL query), with
    ``get_bytes``'s errors and retries."""
    return _retried(lambda: _request_bytes(http, "POST", url, body), retries)


def _retried(request: Callable[[], bytes], retries: int) -> bytes:
    attempt = 0
    while True:
        try:
            return request()
        except WebUnavailable as e:
            delay = e.retry_after if e.retry_after is not None else RETRY_BACKOFF * 2**attempt
            if attempt >= retries or delay > MAX_RETRY_DELAY:
                raise
            sleep(delay)
            attempt += 1


def _request_bytes(http: httpx2.Client, method: str, url: str, body: Any = None) -> bytes:
    try:
        with http.stream(method, url, json=body) as response:
            if response.status_code in (404, 410):
                raise WebNotFound(f"{url}: not found ({response.status_code})")
            if response.status_code in RETRY_STATUSES:
                raise WebUnavailable(f"{url}: HTTP {response.status_code}", retry_after(response))
            if response.status_code != 200:
                raise WebError(f"{url}: HTTP {response.status_code}")
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise WebError(f"{url}: larger than {MAX_BYTES} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx2.TransportError as e:
        raise WebUnavailable(f"{url}: {e}") from e
    except httpx2.HTTPError as e:
        raise WebError(f"{url}: {e}") from e


def fetch(
    url: str, transport: httpx2.BaseTransport | None = None, proxy: str | None = None
) -> bytes:
    with client(transport, proxy) as http:
        return get_bytes(http, url)
