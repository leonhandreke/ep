"""add playlist and playlist_item

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-28

A playlist item is a recording (with the track it was added from, optional) or a radio
tracklist entry, exactly one; it goes with what it points at (``ON DELETE CASCADE``; a
deleted track only clears ``track_id``). Positions are unique per playlist, checked at
commit (deferred), so a reorder can swap them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "playlist",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.CheckConstraint("name <> ''", name=op.f("ck_playlist_name_not_empty")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_playlist")),
    )
    op.create_table(
        "playlist_item",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("playlist_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("recording_id", sa.Uuid(), nullable=True),
        sa.Column("track_id", sa.Uuid(), nullable=True),
        sa.Column("radio_entry_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "(recording_id IS NULL) <> (radio_entry_id IS NULL)",
            name=op.f("ck_playlist_item_recording_or_radio_entry"),
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_playlist_item_position_not_negative")),
        sa.CheckConstraint(
            "track_id IS NULL OR recording_id IS NOT NULL",
            name=op.f("ck_playlist_item_track_of_recording"),
        ),
        sa.ForeignKeyConstraint(
            ["playlist_id"],
            ["playlist.id"],
            name=op.f("fk_playlist_item_playlist_id_playlist"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["radio_entry_id"],
            ["radio_episode_track.id"],
            name=op.f("fk_playlist_item_radio_entry_id_radio_episode_track"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["recording.id"],
            name=op.f("fk_playlist_item_recording_id_recording"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["track.id"],
            name=op.f("fk_playlist_item_track_id_track"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_playlist_item")),
        sa.UniqueConstraint(
            "playlist_id",
            "position",
            deferrable=True,
            initially="DEFERRED",
            name=op.f("uq_playlist_item_playlist_id_position"),
        ),
    )
    op.create_index(
        op.f("ix_playlist_item_radio_entry_id"), "playlist_item", ["radio_entry_id"], unique=False
    )
    op.create_index(
        op.f("ix_playlist_item_recording_id"), "playlist_item", ["recording_id"], unique=False
    )
    op.create_index(op.f("ix_playlist_item_track_id"), "playlist_item", ["track_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_playlist_item_track_id"), table_name="playlist_item")
    op.drop_index(op.f("ix_playlist_item_recording_id"), table_name="playlist_item")
    op.drop_index(op.f("ix_playlist_item_radio_entry_id"), table_name="playlist_item")
    op.drop_table("playlist_item")
    op.drop_table("playlist")
