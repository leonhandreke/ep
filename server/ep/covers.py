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

A recording's cover is that of the oldest release group with a cover it is on. A
recording on no release group (a loose track: a single YouTube video, ...) has the
picture embedded in its file as its cover (``GET /covers/recording/{id}``): the file
of its own (``recording_files``: its preferred source if that is a file, else its oldest
file; not a slice of a larger file, and none for a recording without a file) is read
for one the first time the cover is asked for (``read_file_cover``), not when it is
imported, so files imported before are read too. The picture is stored as covers are
(``_covers/source/``) and the file source remembers it (``Source.cover_uri``,
``cover_checked``). Until the file is read the URL has no version (revalidated by
ETag); once read, it is versioned, or null if the file has no picture.
"""

import hashlib
import logging
import os
import tempfile
import uuid
from collections.abc import Iterable
from pathlib import Path

from sqlmodel import Session, col, select

from ep import API_PREFIX
from ep.metadata.musicbrainz import MBRelease, MusicBrainz, MusicBrainzError
from ep.models import Recording, ReleaseGroup, Source, SourceKind
from ep.probe import embedded_cover
from ep.repositories import InvalidUri, NotInRepository, confined_path, try_local_path, uri_of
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
    """``/api/covers/<kind>/<id>?v=<version>`` for an entity's image; None without one."""
    return f"{API_PREFIX}/covers/{kind}/{entity_id}?v={image_version(uri)}" if uri else None


def cover_file(uri: str, settings: Settings) -> Path | None:
    """The file of an image EP wrote (in the managed repository's covers dir); None for
    any other URI."""
    path = try_local_path(uri, settings)
    if path is None or not path.is_relative_to(covers_dir(settings.library_dir)):
        return None
    return path


def write_image(kind: str, entity_id: uuid.UUID, data: bytes, settings: Settings) -> str:
    """Write ``data`` as the image of an entity (``kind``: ``release-group``,
    ``radio-show``, ``radio-episode``; ``source`` for the picture in a file) under the
    covers dir and return its URI.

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


def recording_files(
    session: Session, recording_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Source]:
    """The file of its own of each of the recordings that has one (a ``file`` source of
    the recording): its preferred source if that is one, else its oldest (one query)."""
    ids = set(recording_ids)
    if not ids:
        return {}
    rows = session.exec(
        select(Source, Recording.preferred_source_id)
        .join(Recording, col(Source.recording_id) == Recording.id)
        .where(col(Source.recording_id).in_(ids), Source.kind == SourceKind.file)
        .order_by(col(Source.created_at), col(Source.id))
    )
    files: dict[uuid.UUID, Source] = {}
    for source, preferred in rows:
        assert source.recording_id is not None
        if source.recording_id not in files or source.id == preferred:
            files[source.recording_id] = source
    return files


def recording_cover_url(recording_id: uuid.UUID, file: Source) -> str | None:
    """The cover URL of a recording on no release group, from its file
    (``recording_files``): versioned once the file was read for a picture, without a
    version before (the first request reads it); None if the file has none."""
    if not file.cover_checked:
        return f"{API_PREFIX}/covers/recording/{recording_id}"
    return image_url("recording", recording_id, file.cover_uri)


def read_file_cover(file: Source, settings: Settings) -> bool:
    """Read the picture embedded in a file source, once (``cover_checked``): store it as
    covers are and point ``cover_uri`` at it. A picture that is not a JPEG, PNG or WebP
    image counts as none. False if the file is not there (nothing is recorded: it is
    read when it is back)."""
    if file.cover_checked:
        return True
    try:
        path = confined_path(file.uri or "", settings)
    except InvalidUri, NotInRepository:
        return False
    if not path.is_file():
        return False
    uri = None
    if (found := embedded_cover(path)) is not None:
        try:
            uri = write_image("source", file.id, found.data, settings)
        except ValueError as e:
            logger.info("picture in %s not used: %s", file.uri, e)
    file.cover_uri, file.cover_checked = uri, True
    return True
