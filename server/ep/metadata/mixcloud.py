"""Mixcloud: a cloudcast (an uploaded show or mix) with its tracklist, from Mixcloud's
GraphQL API (``POST https://app.mixcloud.com/graphql``, ``cloudcastLookup``; the one
the website uses, public and undocumented; introspection is off).

A cloudcast has a name, a description, a publish date, its length, tags, a picture and
its owner (the account that uploaded it: username, display name, biography, picture).
Its tracklist is ``sections``, in order: a ``TrackSection`` is an artist and a song
name, a ``ChapterSection`` (``chapter``, in practice always ``"UNKNOWN"``) a stretch
that is no track the uploader named (talk, an unidentified track); both have
``startSeconds`` (seconds into the cloudcast), null where the uploader gave no times.
Many cloudcasts have no tracklist at all (``sections`` empty). Nothing identifies a
track beyond its text (no ISRC, no MBID, no id).

Pictures are ``urlRoot`` paths, served by ``thumbnailer.mixcloud.com`` at a requested
size (``picture_url``). The audio is not in the API: yt-dlp downloads it from the
cloudcast's page. Exclusive (Mixcloud Select) cloudcasts are subscriber-only;
``is_exclusive`` says so (yt-dlp cannot download them).

The API is undocumented: responses are validated against the models here and anything
unexpected (GraphQL errors, a missing field, a section of another type) raises
``MixcloudUnexpectedResponse`` with the details. A cloudcast that is not there is
``cloudcastLookup: null`` (``MixcloudNotFound``). Usernames and slugs are
case-insensitive (``cloudcastLookup`` finds ``LeFtOoO`` as ``leftooo``): the canonical
URL is lowercase. Requests send the generic ``ep.metadata.web`` User-Agent, nothing
personal.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from urllib.parse import unquote, urlsplit

import httpx2
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from ep.metadata.web import WebError, WebNotFound, client, post_json

API = "https://app.mixcloud.com/graphql"
THUMBNAILER = "https://thumbnailer.mixcloud.com/unsafe"
# Pixels (square) of the pictures fetched.
PICTURE_SIZE = 1024
# Letters of any script (slugs keep "ü": ``roman-flügel``), digits, ``_``, ``-``, ``.``.
_NAME = r"[\w-][\w.-]*"
_CLOUDCAST_PATH = re.compile(rf"^/({_NAME})/({_NAME})/?$")
# First path segments that are Mixcloud's own pages, not a user.
_RESERVED_USERS = {
    "about",
    "categories",
    "dashboard",
    "developers",
    "discover",
    "live",
    "mixcloud",
    "pro",
    "search",
    "select",
    "settings",
    "tag",
    "upload",
}
# Second path segments that are a user's pages, not a cloudcast.
_USER_PAGES = {
    "favorites",
    "followers",
    "following",
    "listens",
    "playlists",
    "reposts",
    "stream",
    "uploads",
}

QUERY = """
query EpCloudcast($username: String!, $slug: String!) {
  cloudcastLookup(lookup: {username: $username, slug: $slug}) {
    name
    slug
    description
    publishDate
    audioLength
    isExclusive
    picture { urlRoot }
    owner { username displayName biog picture { urlRoot } }
    tags { tag { name } }
    sections {
      __typename
      ... on TrackSection { artistName songName startSeconds }
      ... on ChapterSection { chapter startSeconds }
    }
  }
}
"""


class MixcloudError(Exception):
    """A cloudcast could not be read from Mixcloud."""


class MixcloudNotFound(MixcloudError):
    """The cloudcast does not exist (any more), or is private."""


class MixcloudUnreachable(MixcloudError):
    """Mixcloud could not be reached or answered with an error (network, server error, a
    bot check): worth a retry."""


class MixcloudUnexpectedResponse(MixcloudError):
    """Mixcloud answered with something EP does not understand: the API changed."""


# URLs


@dataclass(frozen=True)
class CloudcastRef:
    # Lowercase (``cloudcast_ref``).
    user: str
    slug: str

    @property
    def url(self) -> str:
        """The canonical cloudcast page URL (Mixcloud's own end in a slash)."""
        return f"https://www.mixcloud.com/{self.user}/{self.slug}/"


def cloudcast_ref(url: str) -> CloudcastRef | None:
    """User and slug of a Mixcloud cloudcast page URL
    (``https://www.mixcloud.com/<user>/<slug>/``, with or without ``www.`` or ``m.``,
    query, fragment or trailing slash; percent-encoded letters decoded), lowercase,
    else None (a user's own pages such as ``/<user>/uploads/`` and Mixcloud's, such as
    ``/discover/<tag>/``, are not cloudcasts)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in (
        "mixcloud.com",
        "www.mixcloud.com",
        "m.mixcloud.com",
    ):
        return None
    # Pasted URLs have non-ASCII letters percent-encoded; Mixcloud's API wants them as is.
    if (m := _CLOUDCAST_PATH.match(unquote(parts.path))) is None:
        return None
    user, slug = m.group(1).lower(), m.group(2).lower()
    if user in _RESERVED_USERS or slug in _USER_PAGES:
        return None
    return CloudcastRef(user, slug)


def picture_url(url_root: str, size: int = PICTURE_SIZE) -> str:
    return f"{THUMBNAILER}/{size}x{size}/{url_root}"


# Models. Unknown fields are ignored; the fields used are validated.


class MixcloudModel(BaseModel):
    model_config = ConfigDict(frozen=True, populate_by_name=True)


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


OptionalText = Annotated[str | None, BeforeValidator(_blank_to_none)]


class Picture(MixcloudModel):
    url_root: OptionalText = Field(None, alias="urlRoot")

    @property
    def url(self) -> str | None:
        return picture_url(self.url_root) if self.url_root else None


class Owner(MixcloudModel):
    username: str
    display_name: str = Field(alias="displayName")
    biog: OptionalText = None
    picture: Picture | None = None


class TrackSection(MixcloudModel):
    type: Literal["TrackSection"] = Field(alias="__typename")
    artist_name: str = Field(alias="artistName")
    song_name: str = Field(alias="songName")
    start_seconds: float | None = Field(alias="startSeconds")

    @property
    def start_ms(self) -> int | None:
        return round(self.start_seconds * 1000) if self.start_seconds is not None else None


class ChapterSection(MixcloudModel):
    type: Literal["ChapterSection"] = Field(alias="__typename")
    chapter: str | None = None
    start_seconds: float | None = Field(alias="startSeconds")

    @property
    def start_ms(self) -> int | None:
        return round(self.start_seconds * 1000) if self.start_seconds is not None else None


Section = Annotated[TrackSection | ChapterSection, Field(discriminator="type")]


class TagName(MixcloudModel):
    name: str


class Tag(MixcloudModel):
    tag: TagName


class Cloudcast(MixcloudModel):
    name: str
    slug: str
    description: OptionalText = None
    publish_date: datetime | None = Field(None, alias="publishDate")
    # Seconds.
    audio_length: int | None = Field(None, alias="audioLength")
    is_exclusive: bool = Field(False, alias="isExclusive")
    picture: Picture | None = None
    owner: Owner
    tags: list[Tag] = Field(default_factory=list)
    sections: list[Section]

    @property
    def tracks(self) -> list[TrackSection]:
        """The tracklist: the track sections, in order."""
        return [s for s in self.sections if isinstance(s, TrackSection)]

    @property
    def tag_names(self) -> list[str]:
        return [t.tag.name for t in self.tags]


class _Data(MixcloudModel):
    cloudcast: Cloudcast | None = Field(alias="cloudcastLookup")


class _Response(MixcloudModel):
    data: _Data | None = None
    errors: list[dict[str, Any]] = Field(default_factory=list)


def time_ranges(
    sections: list[TrackSection | ChapterSection],
) -> list[tuple[int | None, int | None]]:
    """(start, end) in ms of each track section within the cloudcast: from its start up
    to the next section's (a track or a chapter) that starts later, or open-ended for
    the last one; (None, None) without a start."""
    starts = [s.start_ms for s in sections if s.start_ms is not None]
    ranges: list[tuple[int | None, int | None]] = []
    for section in sections:
        if not isinstance(section, TrackSection):
            continue
        start = section.start_ms
        if start is None:
            ranges.append((None, None))
            continue
        later = [s for s in starts if s > start]
        ranges.append((start, min(later) if later else None))
    return ranges


def parse_cloudcast(data: bytes) -> Cloudcast | None:
    """The cloudcast of an API response, None if it is not there (``cloudcastLookup:
    null``); ``MixcloudUnexpectedResponse`` for GraphQL errors or an unknown shape."""
    try:
        response = _Response.model_validate_json(data)
    except ValidationError as e:
        details = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or '(response)'}: {error['msg']}"
            for error in e.errors()[:5]
        )
        raise MixcloudUnexpectedResponse(f"unexpected Mixcloud response: {details}") from e
    if response.errors:
        messages = "; ".join(str(error.get("message", error)) for error in response.errors[:5])
        raise MixcloudUnexpectedResponse(f"Mixcloud's API answered with errors: {messages}")
    if response.data is None:
        raise MixcloudUnexpectedResponse("Mixcloud's API answered without data")
    return response.data.cloudcast


class Mixcloud:
    """Reads Mixcloud's API. Use as a context manager, or call ``close``."""

    def __init__(self, *, transport: httpx2.BaseTransport | None = None) -> None:
        self._http = client(transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def get_cloudcast(self, ref: CloudcastRef) -> Cloudcast:
        body = {"query": QUERY, "variables": {"username": ref.user, "slug": ref.slug}}
        try:
            data = post_json(self._http, API, body)
        except WebNotFound as e:
            raise MixcloudUnexpectedResponse(f"the API is not there: {e}") from e
        except WebError as e:
            raise MixcloudUnreachable(str(e)) from e
        cloudcast = parse_cloudcast(data)
        if cloudcast is None:
            raise MixcloudNotFound(f"{ref.url}: no such cloudcast (or it is private)")
        if (cloudcast.owner.username.lower(), cloudcast.slug.lower()) != (ref.user, ref.slug):
            raise MixcloudUnexpectedResponse(
                f"asked for {ref.user}/{ref.slug}, Mixcloud answered with "
                f"{cloudcast.owner.username}/{cloudcast.slug}"
            )
        return cloudcast
