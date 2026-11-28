"""Playlist items in order (``ep.models.playlist``): every change to a playlist's items
leaves them at positions 0, 1, ... (a cascade may have left gaps) and makes the playlist
changed now (``updated_at``). Positions are unique per playlist only at commit
(deferred): items never need moving out of the way first."""

import uuid
from collections.abc import Collection, Sequence

from sqlmodel import Session

from ep.models import Playlist, PlaylistItem
from ep.models.base import utcnow


def renumber(playlist: Playlist, items: Sequence[PlaylistItem]) -> None:
    """``items`` (all of the playlist's) at positions 0, 1, ... in this order; the
    playlist changed now."""
    for position, item in enumerate(items):
        item.position = position
    playlist.updated_at = utcnow()


def insert_item(
    session: Session,
    playlist: Playlist,
    position: int | None,
    recording_id: uuid.UUID | None,
    track_id: uuid.UUID | None = None,
    episode_track_id: uuid.UUID | None = None,
) -> PlaylistItem:
    """A new item (a recording, from an album with its ``track_id``, or a radio episode
    track) before the item at ``position`` (None or past the end: at the end)."""
    items = list(playlist.items)
    item = PlaylistItem(
        playlist_id=playlist.id,
        position=len(items),
        recording_id=recording_id,
        track_id=track_id,
        episode_track_id=episode_track_id,
    )
    session.add(item)
    items.insert(len(items) if position is None else min(position, len(items)), item)
    renumber(playlist, items)
    return item


def remove_items(session: Session, playlist: Playlist, item_ids: Collection[uuid.UUID]) -> None:
    """Delete these items of the playlist (each must be one)."""
    items = {item.id: item for item in playlist.items}
    removed = set(item_ids)
    for gone in removed:
        session.delete(items[gone])
    renumber(playlist, [item for item in playlist.items if item.id not in removed])
