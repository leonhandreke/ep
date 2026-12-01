"""The Subsonic wire format: parameters, the ``subsonic-response`` envelope in JSON or
XML, errors, and the ids of EP's rows.

A payload is a dict as the JSON form has it: a nested dict is an element, a list of
dicts repeated elements of the key's name, a scalar an attribute (in XML) and ``None``
left out. Lists of scalars are repeated elements with the value as text, as are the
scalars of ``TEXT_ELEMENTS`` objects (``biography``, ``notes``, ...).
"""

import json
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl

from fastapi import Request, Response
from fastapi.responses import JSONResponse

API_VERSION = "1.16.1"
SERVER_TYPE = "ep"
SERVER_VERSION = "0.1.0"
XML_NAMESPACE = "http://subsonic.org/restapi"
FORM = "application/x-www-form-urlencoded"

# Objects whose scalar fields are child elements with text, not attributes.
TEXT_ELEMENTS = frozenset({"artistInfo", "artistInfo2", "albumInfo"})


class ErrorCode:
    generic = 0
    missing_parameter = 10
    not_found = 70


class SubsonicError(Exception):
    """A failed call: answered with ``status="failed"`` and this code (HTTP 200)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def not_found(what: str) -> SubsonicError:
    return SubsonicError(ErrorCode.not_found, f"{what} not found")


def invalid(message: str) -> SubsonicError:
    return SubsonicError(ErrorCode.generic, message)


@dataclass(frozen=True)
class Params:
    """The call's parameters: the query string and, for POST (``formPost``), the form."""

    items: tuple[tuple[str, str], ...]

    @classmethod
    async def of(cls, request: Request) -> Params:
        items = list(request.query_params.multi_items())
        content_type = request.headers.get("content-type", "")
        if request.method == "POST" and content_type.startswith(FORM):
            # Parsed here: Starlette's form parsing needs python-multipart.
            body = (await request.body()).decode("utf-8", errors="replace")
            items += parse_qsl(body, keep_blank_values=True)
        return cls(tuple(items))

    def get(self, name: str) -> str | None:
        return next((v for k, v in self.items if k == name), None)

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.items if k == name]

    def require(self, name: str) -> str:
        if (value := self.get(name)) is None or value == "":
            raise SubsonicError(ErrorCode.missing_parameter, f"missing parameter {name}")
        return value

    def integer(self, name: str, default: int, low: int = 0, high: int | None = None) -> int:
        value = self.get(name)
        if value is None or value == "":
            return default
        try:
            number = int(value)
        except ValueError:
            raise invalid(f"{name} must be an integer") from None
        number = max(number, low)
        return min(number, high) if high is not None else number

    def optional_int(self, name: str) -> int | None:
        value = self.get(name)
        if value is None or value == "":
            return None
        try:
            return int(value)
        except ValueError:
            raise invalid(f"{name} must be an integer") from None

    def ints(self, name: str) -> list[int]:
        try:
            return [int(v) for v in self.all(name)]
        except ValueError:
            raise invalid(f"{name} must be an integer") from None


# Ids


class Kind(StrEnum):
    """The prefix of an id: what it names."""

    artist = "ar"  # an artist
    show = "rs"  # a radio show, as an artist
    album = "al"  # a release group
    loose = "la"  # an artist's loose recordings, as an album
    episode = "re"  # a radio episode, as an album
    track = "tr"  # a track (recording on a release group), as a song
    recording = "rc"  # a recording outside an album (a loose one, or a playlist item)
    episode_song = "es"  # a radio episode's whole file, as a song
    episode_track = "rt"  # a radio tracklist entry (its slice), as a song: in playlists
    playlist = "pl"


def make_id(kind: Kind, id: uuid.UUID) -> str:
    return f"{kind.value}-{id}"


def parse_id(value: str, *kinds: Kind) -> tuple[Kind, uuid.UUID]:
    """An id of one of ``kinds`` (all if none given); "not found" for anything else."""
    prefix, _, rest = value.partition("-")
    try:
        kind = Kind(prefix)
        id = uuid.UUID(rest)
    except ValueError:
        raise not_found(f"id {value}") from None
    if kinds and kind not in kinds:
        raise not_found(f"id {value}")
    return kind, id


# Rendering


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _scalar(value: Any) -> Any:
    if isinstance(value, datetime):
        return timestamp(value)
    if isinstance(value, (uuid.UUID, date)):
        return str(value)
    return value


def _json(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_json(v) for v in value if v is not None]
    return _scalar(value)


def _text(value: Any) -> str:
    value = _scalar(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _fill(element: ET.Element, payload: dict[str, Any], as_text: bool) -> None:
    for key, value in payload.items():
        if value is None:
            continue
        if isinstance(value, dict):
            _fill(ET.SubElement(element, key), value, key in TEXT_ELEMENTS)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _fill(ET.SubElement(element, key), item, key in TEXT_ELEMENTS)
                elif item is not None:
                    ET.SubElement(element, key).text = _text(item)
        elif as_text:
            ET.SubElement(element, key).text = _text(value)
        else:
            element.set(key, _text(value))


def _envelope(status: str) -> dict[str, Any]:
    return {
        "status": status,
        "version": API_VERSION,
        "type": SERVER_TYPE,
        "serverVersion": SERVER_VERSION,
        "openSubsonic": True,
    }


def render(params: Params, payload: dict[str, Any], status: str = "ok") -> Response:
    """The envelope with ``payload`` in the format asked for (``f``: xml, json; jsonp
    with ``callback``)."""
    body = _envelope(status) | payload
    match params.get("f"):
        case "json":
            return JSONResponse({"subsonic-response": _json(body)})
        case "jsonp":
            callback = params.get("callback") or "callback"
            text = json.dumps({"subsonic-response": _json(body)}, ensure_ascii=False)
            return Response(f"{callback}({text});", media_type="application/javascript")
        case _:
            root = ET.Element("subsonic-response", xmlns=XML_NAMESPACE)
            _fill(root, body, False)
            xml = ET.tostring(root, encoding="unicode", xml_declaration=False)
            return Response(
                '<?xml version="1.0" encoding="UTF-8"?>\n' + xml,
                media_type="application/xml; charset=utf-8",
            )


def render_error(params: Params, error: SubsonicError) -> Response:
    return render(params, {"error": {"code": error.code, "message": error.message}}, "failed")
