"""Notes on entities, their links, backlinks and full-text search over notes.

An entity is named in the path by its MBID or its internal ID. Every entity has a note:
one never written reads as empty. Saves are checked against the ``updated_at`` the
client loaded (several clients may edit the same note; there is no push): a stale save
is a 409 with the current note.

``GET /notes/{type}/{id}`` (no note reads as an empty one, 404 only for a missing
entity): body, ``updated_at``, links with their range in UTF-16 code units (NSRange) and
the target as ``EntityRead`` (title, subtitle, cover URL, MBID). ``PUT`` saves (a blank
body deletes) with ``base_updated_at``, the ``updated_at`` the edit started from (omitted
or null: from an empty note): if the note changed since and the body differs, 409
``NoteConflictRead`` with the current note (the row is locked; of two concurrent first
saves one wins, the other is a 409: ``tests/test_note_concurrency.py``). Resolution of
links: on save into ``target_id``, and again on every read by the UUID written; backlinks
match ``target_id`` or ``target_ref`` against the entity's ID, MBID and release MBID, so
a link keeps working when its target gains an MBID and starts working when a target with
its UUID is created later. Deleting a target nulls ``target_id``: the link reads as
broken (``target: null``), the text stays.

``GET /backlinks/{type}/{id}``: notes linking to exactly this entity, newest edit first,
each with its entity and the line around each link (links shown as display text or
title, long lines cut, highlight range). ``GET /notes/search?q=`` is Postgres full-text
search (``websearch_to_tsquery`` on the expression GIN index over ``ep_note_text(body)``,
migration 0010; code left as written is an approximation of the parser's CommonMark
rules), snippets from ``ts_headline`` with highlight ranges; the query goes in as a bound
parameter, so any text is a valid query.
"""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, literal_column
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from ep.api.deps import PAGED, PageDep, SessionDep
from ep.api.entities import get_entity_or_404
from ep.api.errors import NOT_FOUND
from ep.api.reads.notes import (
    backlink_reads,
    current_note_read,
    note_entities,
    note_read,
    text_range,
)
from ep.api.schemas import (
    BacklinkRead,
    NoteConflictRead,
    NoteRead,
    NoteSearchHitRead,
    NoteWrite,
    SnippetRead,
)
from ep.models import NOTE_SEARCH_CONFIG, EntityType, Note, note_document
from ep.notes import store

router = APIRouter(tags=["notes"])

NOTE_CONFLICT: dict[int | str, dict[str, Any]] = {
    status.HTTP_409_CONFLICT: {
        "model": NoteConflictRead,
        "description": "The note changed since the edit started",
    }
}
# ts_headline marks matches with these (not in Markdown text); turned into ranges.
_START, _STOP = "\x02", "\x03"
_HEADLINE_OPTIONS = (
    f"StartSel={_START}, StopSel={_STOP}, MinWords=12, MaxWords=30, "
    'MaxFragments=2, FragmentDelimiter=" … "'
)


@router.get("/notes/search", responses=PAGED)
def search_notes(
    session: SessionDep,
    page: PageDep,
    q: Annotated[str, Query(min_length=1)],
    types: Annotated[list[EntityType], Query(default_factory=list)],
) -> list[NoteSearchHitRead]:
    """Notes matching ``q`` (Postgres full-text search, web search syntax: words,
    ``"a phrase"``, ``or``, ``-word``), best first, with the entity each belongs to and
    a snippet. Case- and accent-insensitive, no stemming (notes mix languages); links
    count as their display text. ``types`` (repeatable) limits the entity types."""
    config = literal_column(f"'{NOTE_SEARCH_CONFIG}'::regconfig")
    query = func.websearch_to_tsquery(config, q)
    document = note_document(col(Note.body))
    rank = func.ts_rank(document, query)
    headline = func.ts_headline(config, func.ep_note_text(Note.body), query, _HEADLINE_OPTIONS)
    statement = select(Note, rank, headline).where(document.op("@@")(query))
    if types:
        statement = statement.where(col(Note.entity_type).in_(types))
    rows = session.exec(
        page.apply(session, statement).order_by(
            rank.desc(), col(Note.updated_at).desc(), col(Note.id)
        )
    ).all()
    sources = note_entities(session, [note for note, _, _ in rows])
    return [
        NoteSearchHitRead(
            source=sources[note.entity_id],
            note_updated_at=note.updated_at,
            snippet=_headline_snippet(text),
            rank=score,
        )
        for note, score, text in rows
        if note.entity_id in sources
    ]


@router.get("/notes/{type}/{id}", responses=NOT_FOUND)
def get_note(type: EntityType, id: uuid.UUID, session: SessionDep) -> NoteRead:
    """The note of an entity (``id``: its MBID or internal ID; a track's note is its
    recording's). An entity without a note has an empty one. Links come with their
    range in the body and the entity they point at (null: broken), so the editor can
    show them without further requests."""
    entity = get_entity_or_404(session, type, id)
    return current_note_read(session, type, entity.id)


@router.put("/notes/{type}/{id}", response_model=NoteRead, responses=NOT_FOUND | NOTE_CONFLICT)
def save_note(
    type: EntityType, id: uuid.UUID, body: NoteWrite, session: SessionDep
) -> NoteRead | JSONResponse:
    """Save the note of an entity; an empty body deletes it. ``base_updated_at`` is the
    ``updated_at`` the edit started from: if the note changed since (and the new body
    differs from the current one), nothing is saved and the answer is a 409 with the
    current note. Links are parsed and resolved again on every save."""
    entity = get_entity_or_404(session, type, id)
    current = store.get_note(session, type, entity.id, lock=True)
    current_body = current.body if current is not None else ""
    current_at = current.updated_at if current is not None else None
    if not _same_version(current_at, body.base_updated_at) and body.body != current_body:
        return _conflict(session, type, entity.id, current)
    try:
        with session.begin_nested():
            note = store.save_note(session, type, entity.id, body.body)
    except IntegrityError:  # another client created the note meanwhile
        return _conflict(session, type, entity.id, store.get_note(session, type, entity.id))
    session.commit()
    return note_read(session, type, entity.id, note)


# Clients may send ``updated_at`` back at millisecond precision (NSDate and
# ISO8601DateFormatter do not keep microseconds): within this, it is the same version.
VERSION_TOLERANCE = timedelta(milliseconds=1)


def _same_version(current: datetime | None, base: datetime | None) -> bool:
    if current is None or base is None:
        return current is base
    return abs(current - base) < VERSION_TOLERANCE


def _conflict(
    session: Session, entity_type: EntityType, entity_id: uuid.UUID, note: Note | None
) -> JSONResponse:
    conflict = NoteConflictRead(
        detail="the note changed since the edit started",
        current=note_read(session, entity_type, entity_id, note),
    )
    return JSONResponse(conflict.model_dump(mode="json"), status_code=status.HTTP_409_CONFLICT)


@router.get("/backlinks/{type}/{id}", responses=NOT_FOUND)
def list_backlinks(type: EntityType, id: uuid.UUID, session: SessionDep) -> list[BacklinkRead]:
    """Notes that link to this entity (exactly this entity: a link to a recording is
    not a backlink of its release group), most recently edited first, each with the
    entity it belongs to and the line around each link."""
    return backlink_reads(session, type, get_entity_or_404(session, type, id))


def _headline_snippet(headline: str) -> SnippetRead:
    """A ``ts_headline`` result as text (line breaks as spaces) and highlight ranges."""
    text, highlights, start = "", [], 0
    for char in headline:
        if char == _START:
            start = len(text)
        elif char == _STOP:
            highlights.append((start, len(text)))
        else:
            text += " " if char in "\r\n" else char
    return SnippetRead(text=text, highlights=[text_range(text, s, e) for s, e in highlights])
