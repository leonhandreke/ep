"""HTTP Basic authentication, off unless ``EP_AUTH_USERNAME`` and ``EP_AUTH_PASSWORD``
are set (``ep.settings``).

``BasicAuth`` is an ASGI middleware, so it guards HTTP requests and the relay's
WebSockets alike: without the right ``Authorization: Basic`` header a request is answered
401 (with ``WWW-Authenticate``), a WebSocket is closed before it is accepted (the
client sees 403). Open to anyone: ``/health`` (container health checks), the Subsonic
API, which checks its own credentials (``subsonic_credentials_valid``: Subsonic players
send ``u`` and ``p`` or ``t`` and ``s`` as parameters, not a header), and what a shared
link shows: the share page (``/share``) and the public API it reads (``/api/share/``,
``ep.api.share``: read only, an album, recording or playlist by its ID).
"""

import base64
import binascii
import hashlib
import secrets
from collections.abc import Callable

from starlette.types import ASGIApp, Receive, Scope, Send

from ep import API_PREFIX
from ep.settings import Settings, get_settings

OPEN_PATHS = ("/health", f"{API_PREFIX}/health", "/share")
OPEN_PREFIXES = ("/subsonic/", f"{API_PREFIX}/share/", "/share/")


def _equal(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode(), expected.encode())


def basic_credentials(header: str | None) -> tuple[str, str] | None:
    """The user name and password of an ``Authorization: Basic`` header."""
    if not header:
        return None
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode()
    except binascii.Error, UnicodeDecodeError:
        return None
    username, colon, password = decoded.partition(":")
    return (username, password) if colon else None


def credentials_valid(settings: Settings, username: str, password: str) -> bool:
    """Both compared, in constant time; True when auth is off."""
    if not settings.auth_enabled:
        return True
    assert settings.auth_username is not None and settings.auth_password is not None
    return _equal(username, settings.auth_username) & _equal(password, settings.auth_password)


def header_valid(settings: Settings, header: str | None) -> bool:
    if not settings.auth_enabled:
        return True
    credentials = basic_credentials(header)
    return credentials is not None and credentials_valid(settings, *credentials)


def subsonic_credentials_valid(
    settings: Settings,
    header: str | None,
    username: str | None,
    password: str | None,
    token: str | None,
    salt: str | None,
) -> bool:
    """A Subsonic call's credentials: a Basic header, or the user ``u`` with the password
    ``p`` (plain, or ``enc:`` and its UTF-8 bytes in hex) or the token ``t`` (the hex MD5
    of the password followed by the salt ``s``)."""
    if not settings.auth_enabled or header_valid(settings, header):
        return True
    if username is None:
        return False
    assert settings.auth_password is not None
    if password is not None:
        if password.startswith("enc:"):
            try:
                password = bytes.fromhex(password.removeprefix("enc:")).decode()
            except ValueError:
                return False
        return credentials_valid(settings, username, password)
    if token is not None and salt is not None:
        expected = hashlib.md5((settings.auth_password + salt).encode()).hexdigest()
        return credentials_valid(settings, username, settings.auth_password) & _equal(
            token.lower(), expected
        )
    return False


def _settings(scope: Scope) -> Settings:
    """The app's settings (tests override ``get_settings`` as for the endpoints)."""
    app = scope.get("app")
    overrides: dict[Callable[..., object], Callable[..., object]] = getattr(
        app, "dependency_overrides", {}
    )
    settings = overrides.get(get_settings, get_settings)()
    assert isinstance(settings, Settings)
    return settings


class BasicAuth:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        settings = _settings(scope)
        path: str = scope["path"]
        if (
            not settings.auth_enabled
            or path in OPEN_PATHS
            or path.startswith(OPEN_PREFIXES)
            or header_valid(settings, _header(scope, b"authorization"))
        ):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"www-authenticate", b'Basic realm="EP", charset="UTF-8"'),
                    (b"content-type", b"application/json"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b'{"detail":"Not authenticated"}'})


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope["headers"]:
        if key == name:
            return value.decode("latin-1")
    return None
