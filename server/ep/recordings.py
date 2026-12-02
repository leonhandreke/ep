"""Merging two recordings that are the same (``POST /recordings/{id}/merge-into/{other}``,
and the NTS import when a radio entry's loose recording turns out to be a library
recording, ``ep.importers.radio_albums``).

``merge_recordings`` moves everything that refers to one recording to the other and
deletes the first: the radio entries that play it and its sources (files, links and
radio slices), its tracks on release groups, playlist items, review candidates, external
IDs (those the other lacks), its tags, its note (appended to the other's, if that has
one) and the links to it (``note_link.target_id``: the notes' text is never rewritten;
reads fall back on the saved target when the UUID written names nothing, so a link by
the deleted recording's internal ID keeps working until its note is saved again). The
other recording keeps its title, credit and length (gaining the length, the MBID and
the preferred source if it has none). Two recordings with different MBIDs are not
merged (``MergeConflict``): MusicBrainz says they are not the same.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy import update
from sqlmodel import Session, col, select

from ep.models import (
    EntityTag,
    EntityType,
    ExternalId,
    NoteLink,
    RadioEpisodeTrack,
    Recording,
    Source,
)
from ep.notes.store import get_note, save_note
from ep.radio import delete_recording_row

# The tables whose ``recording_id`` refers to a recording (the merge moves them).
_REFERRING = ("radio_episode_track", "source", "track", "playlist_item", "match_candidate")


class MergeConflict(ValueError):
    """The two recordings cannot be merged (why: ``str()``)."""


def merge_recordings(session: Session, merged: Recording, into: Recording) -> None:
    """Move everything that refers to ``merged`` to ``into`` and delete ``merged`` (see
    the module docstring). Raises ``MergeConflict`` for the same recording or two
    different MBIDs. Flushes; the caller commits."""
    if merged.id == into.id:
        raise MergeConflict("a recording cannot be merged into itself")
    if merged.mbid is not None and into.mbid is not None and merged.mbid != into.mbid:
        raise MergeConflict(
            f"recording {merged.id} is MusicBrainz recording {merged.mbid}, recording "
            f"{into.id} is {into.mbid}: not the same"
        )
    session.flush()
    old, new = merged.id, into.id
    for name in _REFERRING:
        table = sa.table(name, sa.column("recording_id"))
        session.exec(update(table).where(table.c.recording_id == old).values(recording_id=new))
    _move_external_ids(session, old, new)
    _move_tags(session, old, new)
    _move_note(session, old, new)
    session.exec(
        update(NoteLink)
        .where(col(NoteLink.target_type) == EntityType.recording, col(NoteLink.target_id) == old)
        .values(target_id=new)
    )
    mbid, length, preferred = merged.mbid, merged.length_ms, merged.preferred_source_id
    session.expire_all()
    merged = session.get_one(Recording, old)
    into = session.get_one(Recording, new)
    merged.mbid = None
    merged.preferred_source_id = None
    session.flush()
    if into.mbid is None:
        into.mbid = mbid
    if into.length_ms is None:
        into.length_ms = length
    if into.preferred_source_id is None:
        into.preferred_source_id = preferred
    delete_recording_row(session, merged)


def _move_external_ids(session: Session, old: uuid.UUID, new: uuid.UUID) -> None:
    def of(id: uuid.UUID) -> list[ExternalId]:
        query = select(ExternalId).where(
            ExternalId.entity_type == EntityType.recording, ExternalId.entity_id == id
        )
        return list(session.exec(query).all())

    known = {(e.scheme, e.value) for e in of(new)}
    for external_id in of(old):
        if (external_id.scheme, external_id.value) in known:
            session.delete(external_id)
        else:
            external_id.entity_id = new
    session.flush()


def _move_tags(session: Session, old: uuid.UUID, new: uuid.UUID) -> None:
    def of(id: uuid.UUID) -> list[EntityTag]:
        query = select(EntityTag).where(
            EntityTag.entity_type == EntityType.recording, EntityTag.entity_id == id
        )
        return list(session.exec(query).all())

    known = {tag.tag_id for tag in of(new)}
    for tag in of(old):
        if tag.tag_id in known:
            session.delete(tag)
        else:
            tag.entity_id = new
    session.flush()


def _move_note(session: Session, old: uuid.UUID, new: uuid.UUID) -> None:
    """The merged recording's note becomes the other's, or is appended to it."""
    note = get_note(session, EntityType.recording, old)
    if note is None:
        return
    other = get_note(session, EntityType.recording, new)
    if other is None:
        note.entity_id = new
        session.flush()
        return
    body = f"{other.body.rstrip()}\n\n{note.body}"
    session.delete(note)
    session.flush()
    save_note(session, EntityType.recording, new, body)


def has_library_source(session: Session, recording_id: uuid.UUID) -> bool:
    """Whether the recording has a source that is not a radio slice (a file, a link)."""
    slice_ = select(RadioEpisodeTrack.id).where(RadioEpisodeTrack.source_id == Source.id)
    query = select(Source.id).where(Source.recording_id == recording_id, ~slice_.exists())
    return session.exec(query).first() is not None


__all__ = ["MergeConflict", "has_library_source", "merge_recordings"]
