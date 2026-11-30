"""Repositories: the named directories EP reads audio from (and, the managed one, writes
to), and the ``ep://`` URIs that name a file in one.

Repositories are configured, not stored (``Settings.repositories``: the settings file
``EP_CONFIG`` or ``EP_REPOSITORIES``). Each has a name, a ``path`` as the server sees
it, and two flags: ``managed`` (exactly one: EP downloads into it and keeps covers
there) and ``watched`` (the watcher imports new album folders in it, ``ep.jobs.watcher``).

Everything EP stores or shows about a file names it by repository and the path inside
it, never by a path on some machine: ``ep://<repository>/<relative path>``, the path
percent-encoded (``make_uri``: one URI per file, so ``(kind, uri)`` stays unique and a
directory's URI followed by ``/`` is a prefix of the URIs of the files in it). Moving
a repository is changing its ``path`` in the settings; renaming one is not supported
(its files would no longer resolve).

The URI says nothing about how a repository is stored: a repository in blob storage
could take the same URIs (the relative path as the object key). The operations the
rest of EP needs of a repository go through this module (``local_path``,
``confined_path``, ``uri_of``) or are on files these return: read and stat a file, list
a directory, write and move files into the managed repository.

The API has no auth: ``confined_path`` resolves symlinks and checks that the file is
still inside its repository before EP reads it, so that no URI reaches outside the
repositories (``/etc/passwd``).
"""

import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from ep.settings import Settings

SCHEME = "ep"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


class Repository(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Absolute path as the server sees it.
    path: Path
    # EP downloads into it and writes covers there (exactly one repository).
    managed: bool = False
    # The watcher imports new album folders in it.
    watched: bool = False


class InvalidUri(ValueError):
    """Not an ``ep://`` URI in its one canonical form."""


class NotInRepository(ValueError):
    """The URI's repository is not configured, the path is in no repository, or the
    file (symlinks resolved) lies outside its repository."""


def check_repositories(repositories: dict[str, Repository]) -> None:
    """Raise ValueError unless the configuration is usable: valid names, absolute paths
    that do not contain one another (a file would have two URIs), exactly one managed."""
    for name, repository in repositories.items():
        if not NAME.fullmatch(name):
            raise ValueError(f"repository name {name!r}: lowercase letters, digits and -")
        if not repository.path.is_absolute():
            raise ValueError(f"repository {name}: path must be absolute")
    managed = [name for name, repository in repositories.items() if repository.managed]
    if len(managed) != 1:
        raise ValueError(f"exactly one repository must be managed, not {len(managed)}")
    items = sorted(repositories.items())
    for i, (name, repository) in enumerate(items):
        for other, other_repository in items[i + 1 :]:
            a, b = repository.path, other_repository.path
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError(f"repositories {name} and {other} overlap")


def _check_relative(relative: PurePosixPath) -> None:
    if relative.is_absolute() or any(part in ("..", ".") for part in relative.parts):
        raise InvalidUri(f"not a relative path inside a repository: {relative}")


def make_uri(repository: str, relative: PurePosixPath | str = "") -> str:
    """The URI of ``relative`` (a file or directory; empty: the repository itself)."""
    if not NAME.fullmatch(repository):
        raise InvalidUri(f"not a repository name: {repository!r}")
    path = PurePosixPath(relative)
    _check_relative(path)
    text = "" if path == PurePosixPath(".") else str(path)
    return f"{SCHEME}://{repository}/{quote(text, safe='/')}"


def parse_uri(uri: str) -> tuple[str, PurePosixPath]:
    """The repository and relative path of a URI; InvalidUri unless it is canonical
    (what ``make_uri`` gives)."""
    parts = urlsplit(uri)
    if parts.scheme != SCHEME or not parts.netloc or not parts.path.startswith("/"):
        raise InvalidUri(f"not an {SCHEME}:// URI: {uri}")
    relative = PurePosixPath(unquote(parts.path[1:]) or ".")
    try:
        canonical = make_uri(parts.netloc, relative)
    except InvalidUri:
        raise InvalidUri(f"not a path inside a repository: {uri}") from None
    if canonical != uri:
        raise InvalidUri(f"not in canonical form ({canonical}): {uri}")
    return parts.netloc, relative


def managed(settings: Settings) -> tuple[str, Repository]:
    """The managed repository's name and configuration."""
    return next((n, r) for n, r in settings.repositories.items() if r.managed)


def local_path(uri: str, settings: Settings) -> Path:
    """Where the file of a URI is on this server (no file system access: the path may
    not exist, or lead out of the repository through a symlink; see ``confined_path``).
    InvalidUri, or NotInRepository for an unknown repository."""
    name, relative = parse_uri(uri)
    repository = settings.repositories.get(name)
    if repository is None:
        raise NotInRepository(f"no repository {name!r}: {uri}")
    return repository.path / relative


def confined_path(uri: str, settings: Settings) -> Path:
    """``local_path``, checked to lie inside its repository with symlinks resolved
    (NotInRepository otherwise): for paths EP is about to read."""
    path = local_path(uri, settings)
    name, _ = parse_uri(uri)
    if not path.resolve().is_relative_to(settings.repositories[name].path.resolve()):
        raise NotInRepository(f"outside repository {name}: {uri}")
    return path


def uri_of(path: Path | str, settings: Settings) -> str:
    """The URI of a path on this server (lexically: no symlinks resolved);
    NotInRepository if it is in no repository."""
    path = Path(path)
    for name, repository in settings.repositories.items():
        if path.is_relative_to(repository.path):
            return make_uri(name, PurePosixPath(path.relative_to(repository.path).as_posix()))
    raise NotInRepository(f"not in a repository: {path}")


def try_local_path(uri: str | None, settings: Settings) -> Path | None:
    """``local_path``, or None for no URI, an invalid one or an unknown repository."""
    if not uri:
        return None
    try:
        return local_path(uri, settings)
    except InvalidUri, NotInRepository:
        return None
