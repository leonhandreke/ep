"""Request input checked (422 at the offending field) and turned into what the server
stores, shared by several routers: folders (``ep://`` URIs: imports, repository scans),
sources added or changed (``/sources``, ``/recordings/{id}/sources``)."""

import uuid
from collections.abc import Collection
from pathlib import Path
from typing import Never

from sqlmodel import Session

from ep.api.deps import get_or_422
from ep.api.errors import unprocessable
from ep.api.schemas import RecordingSourceCreate, SourceUpdate
from ep.models import Recording, Source, SourceKind
from ep.probe import ProbeError, probe
from ep.repositories import InvalidUri, NotInRepository, confined_path
from ep.settings import Settings


def check_folder_input(uri: str, settings: Settings, loc: tuple[str, ...]) -> Path:
    """The directory of an ``ep://`` URI (inside its repository); 422 otherwise."""
    path = _repository_path(uri, settings, loc)
    if not path.is_dir():
        raise unprocessable(loc, "not a directory", uri, "value_error")
    return path


def _repository_path(uri: str, settings: Settings, loc: tuple[str, ...]) -> Path:
    try:
        return confined_path(uri, settings)
    except (InvalidUri, NotInRepository) as e:
        raise unprocessable(loc, str(e), uri, "value_error") from None


def _check_source(session: Session, source: Source, settings: Settings) -> None:
    """Validate a new or edited source as a whole; 422 at the offending field."""

    def invalid(field: str, msg: str) -> Never:
        raise unprocessable((field,), msg, getattr(source, field), type="value_error")

    is_slice = source.kind == SourceKind.slice
    if is_slice:
        if source.uri is not None:
            invalid("uri", "a slice has no uri")
        if source.parent_id is None:
            invalid("parent_id", "a slice needs a parent")
        if source.start_ms is None:
            invalid("start_ms", "a slice needs start_ms")
        if source.end_ms is not None and source.end_ms <= (source.start_ms or 0):
            invalid("end_ms", "end_ms must be after start_ms")
    else:
        if source.uri is None:
            invalid("uri", f"a {source.kind} source needs a uri")
        for field in ("start_ms", "end_ms"):
            if getattr(source, field) is not None:
                invalid(field, "only a slice has a time range")
    if source.kind == SourceKind.file:
        _repository_path(source.uri or "", settings, ("uri",))

    if source.recording_id is not None:
        get_or_422(session, Recording, source.recording_id, ("recording_id",))
    ancestor = source.parent_id
    while ancestor is not None:
        if ancestor == source.id:
            invalid("parent_id", "a source cannot derive from itself")
        ancestor = get_or_422(session, Source, ancestor, ("parent_id",)).parent_id


def _fill_file_facts(source: Source, settings: Settings, given: Collection[str] = ()) -> None:
    """Read media type, codec, duration, size and stream facts of a file source from the
    file itself, except the ``given`` ones."""
    try:
        facts = probe(confined_path(source.uri or "", settings))
    except ProbeError as e:
        raise unprocessable(("uri",), str(e), source.uri, type="value_error") from None
    for name, value in facts.audio_facts().items():
        if name not in given:
            setattr(source, name, value)


def add_source(
    session: Session,
    body: RecordingSourceCreate,
    settings: Settings,
    recording_id: uuid.UUID | None = None,
) -> Source:
    """A new source (validated, a file's facts read from it), flushed."""
    source = Source.model_validate(body)
    if recording_id is not None:
        source.recording_id = recording_id
    _check_source(session, source, settings)
    if source.kind == SourceKind.file:
        _fill_file_facts(source, settings, body.model_dump(exclude_none=True))
    session.add(source)
    session.flush()
    return source


def change_source(session: Session, source: Source, body: SourceUpdate, settings: Settings) -> None:
    """Apply a ``PATCH`` to a source (validated), flushed. A file source's ``uri``, and a
    kind to or from ``file``, cannot be changed: files come and go with imports."""
    changes = body.model_dump()
    kind = changes.get("kind", source.kind)
    if SourceKind.file in (kind, source.kind):
        if kind != source.kind:
            raise unprocessable(("kind",), "cannot change to or from file", kind, "value_error")
        if changes.get("uri", source.uri) != source.uri:
            raise unprocessable(
                ("uri",), "a file source's uri cannot be changed", changes["uri"], "value_error"
            )
    with session.no_autoflush:
        source.sqlmodel_update(changes)
        _check_source(session, source, settings)
    session.flush()
