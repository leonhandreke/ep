"""Cover images, stored in the managed repository (never next to files elsewhere).

An image's file name carries a hash of its content, so a new image is a new URI; the
version in an image's URL (``image_url``) is derived from the URI, so the URL changes
whenever the image does and clients can cache it for good.

Covers are uploaded with ``PUT /covers/release-group/{id}`` (the image file as the body)
and stored in ``_covers/`` of the managed repository (``ep.repositories``); rows hold
their ``ep://`` URIs. ``GET /covers/...`` answers ``Cache-Control: immutable`` (a year)
for the current version ``?v=``, else ``no-cache``, with the version as ``ETag``
(``If-None-Match`` gives 304). The URLs are ``cover_url``, ``image_url`` and
``EntityRead.cover_url``.
"""

import hashlib
import logging
import os
import tempfile
import uuid
from pathlib import Path

from ep.metadata.musicbrainz import MBRelease, MusicBrainz, MusicBrainzError
from ep.models import ReleaseGroup
from ep.repositories import try_local_path, uri_of
from ep.settings import Settings

logger = logging.getLogger(__name__)

# Image types accepted as covers: magic bytes -> file extension.
_SIGNATURES = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png"}


def image_extension(data: bytes) -> str | None:
    """File extension for JPEG, PNG or WebP image data; None for anything else."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return next((ext for magic, ext in _SIGNATURES.items() if data.startswith(magic)), None)


def covers_dir(library_dir: Path) -> Path:
    return library_dir / "_covers"


def image_version(uri: str) -> str:
    """The version of an entity's stored image (from its URI: see the module doc)."""
    return hashlib.sha256(uri.encode()).hexdigest()[:12]


def image_url(kind: str, entity_id: uuid.UUID, uri: str | None) -> str | None:
    """``/covers/<kind>/<id>?v=<version>`` for an entity's image; None without one."""
    return f"/covers/{kind}/{entity_id}?v={image_version(uri)}" if uri else None


def cover_file(uri: str, settings: Settings) -> Path | None:
    """The file of an image EP wrote (in the managed repository's covers dir); None for
    any other URI."""
    path = try_local_path(uri, settings)
    if path is None or not path.is_relative_to(covers_dir(settings.library_dir)):
        return None
    return path


def write_image(kind: str, entity_id: uuid.UUID, data: bytes, settings: Settings) -> str:
    """Write ``data`` as the image of an entity (``kind``: ``release-group``,
    ``radio-show``, ``radio-episode``) under the covers dir and return its URI.

    Raises ValueError if the data is not a JPEG, PNG or WebP image.
    """
    if (ext := image_extension(data)) is None:
        raise ValueError("cover must be a JPEG, PNG or WebP image")
    directory = covers_dir(settings.library_dir) / kind
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:16]
    path = directory / f"{entity_id}-{digest}{ext}"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
        tmp.write(data)
    os.chmod(tmp.name, 0o644)  # NamedTemporaryFile creates it 0600
    os.replace(tmp.name, path)
    return uri_of(path, settings)


def replace_image(
    kind: str, entity_id: uuid.UUID, data: bytes, old_uri: str | None, settings: Settings
) -> str:
    """``write_image``, removing the entity's previous image if it had another URI."""
    uri = write_image(kind, entity_id, data, settings)
    if old_uri and old_uri != uri:
        remove_cover_file(old_uri, settings)
    return uri


def set_release_group_cover(release_group: ReleaseGroup, data: bytes, settings: Settings) -> None:
    """Write ``data`` as the release group's cover and point ``cover_uri`` at it.

    Raises ValueError if the data is not a JPEG, PNG or WebP image.
    """
    release_group.cover_uri = replace_image(
        "release-group", release_group.id, data, release_group.cover_uri, settings
    )


def add_release_front_cover(
    release_group: ReleaseGroup, release: MBRelease, musicbrainz: MusicBrainz, settings: Settings
) -> None:
    """The release's Cover Art Archive cover (``MusicBrainz.release_front_cover``: its
    release group's if it has none) for a release group without one; a failure is
    logged, the release group stays without (``POST /musicbrainz/import``,
    ``ep.match_review``)."""
    if release_group.cover_uri is not None:
        return
    try:
        data = musicbrainz.release_front_cover(release)
        if data is not None:
            set_release_group_cover(release_group, data, settings)
    except (MusicBrainzError, ValueError) as e:
        logger.warning("cover of release %s not used: %s", release.id, e)


def remove_cover_file(uri: str, settings: Settings) -> None:
    """Delete a cover file, but only one EP wrote (``cover_file``)."""
    if (path := cover_file(uri, settings)) is not None:
        path.unlink(missing_ok=True)
