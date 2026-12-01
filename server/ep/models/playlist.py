"""Playlists: a name and an ordered list of items (see docs/history/playlists.md).

An item is exactly one of a library recording (``recording_id``, with the track it was
added from for its album, ``track_id``, optional) or a radio episode track
(``episode_track_id``: plays only the track's slice of the episode file). What an item
points at may go (a recording deleted or garbage-collected, an episode deleted or a
track dropped on re-import): the database deletes the item with it (``ON DELETE
CASCADE``; a deleted track only clears ``track_id``), so no ORM relationship points from
the catalogue or radio rows to the items. Positions are 0-based and unique per playlist,
checked at commit (deferred) so reorders can swap; after a cascade they may have gaps,
reads order by them and the next write renumbers.

Tables (migrations 0014 and 0015): ``playlist_item`` has exactly one of ``recording_id``
and ``episode_track_id`` (a check constraint), and ``track_id`` only with a recording. A
recording in a playlist is never deleted as a side effect, like an annotated one; an
episode re-imported keeps its episode tracks (by position) and so their items, a track
NTS dropped goes.

``Recording.in_playlist`` (some playlist holds it as a library item; an episode track
matched to it does not count, like ``GET /playlists?recording_id=``) is a column property
like ``has_note``: a correlated ``EXISTS`` on ``playlist_item.recording_id`` (indexed).
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import column_property
from sqlmodel import Field, Relationship, col

from ep.models.base import Base
from ep.models.catalogue import Recording, Track
from ep.models.radio import RadioEpisodeTrack


class Playlist(Base, table=True):
    __table_args__ = (sa.CheckConstraint("name <> ''", name="name_not_empty"),)

    name: str

    items: list[PlaylistItem] = Relationship(
        back_populates="playlist",
        cascade_delete=True,
        passive_deletes=True,
        sa_relationship_kwargs={"order_by": "PlaylistItem.position"},
    )


class PlaylistItem(Base, table=True):
    __tablename__ = "playlist_item"
    __table_args__ = (
        # Also serves "the items of a playlist".
        sa.UniqueConstraint("playlist_id", "position", deferrable=True, initially="DEFERRED"),
        sa.CheckConstraint(
            "(recording_id IS NULL) <> (episode_track_id IS NULL)",
            name="recording_or_episode_track",
        ),
        sa.CheckConstraint(
            "track_id IS NULL OR recording_id IS NOT NULL", name="track_of_recording"
        ),
        sa.CheckConstraint("position >= 0", name="position_not_negative"),
    )

    playlist_id: uuid.UUID = Field(foreign_key="playlist.id", ondelete="CASCADE")
    position: int
    # A library track. Indexed (also: the cascade): playlists containing a recording.
    recording_id: uuid.UUID | None = Field(
        default=None, foreign_key="recording.id", ondelete="CASCADE", index=True
    )
    # The track of that recording it was added from (its album: cover and title only).
    track_id: uuid.UUID | None = Field(
        default=None, foreign_key="track.id", ondelete="SET NULL", index=True
    )
    # A radio episode track. Indexed (also: the cascade): playlists containing it.
    episode_track_id: uuid.UUID | None = Field(
        default=None, foreign_key="radio_episode_track.id", ondelete="CASCADE", index=True
    )

    playlist: Playlist = Relationship(back_populates="items")
    recording: Recording | None = Relationship()
    track: Track | None = Relationship()
    episode_track: RadioEpisodeTrack | None = Relationship()


# An alias correlated with nothing but the recording: statements that already select
# from ``playlist_item`` (a playlist's items) would otherwise correlate it away.
_item = sa.table("playlist_item", sa.column("recording_id")).alias()
# Declarative mapping: a property assigned to the class is mapped.
setattr(  # noqa: B010
    Recording,
    "in_playlist",
    column_property(
        sa.exists().where(_item.c.recording_id == col(Recording.id)).correlate_except(_item)
    ),
)
