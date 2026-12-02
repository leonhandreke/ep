"""add match_candidate: the review queue of radio entries' MusicBrainz near misses

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-02

A candidate goes with its radio episode track, and with the library recording or track
it names (``ON DELETE CASCADE``). The enums are VARCHAR without a check (as everywhere):
new values need no migration. ``radio_episode_track.musicbrainz_lookup`` gains the values
``accepted`` and ``dismissed`` the same way.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "match_candidate",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("episode_track_id", sa.Uuid(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "open",
                "accepted",
                "rejected",
                name="matchcandidatestate",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "reason",
            sa.Enum(
                "score",
                "title",
                "artist",
                "numbers",
                "duration",
                "ambiguous",
                "unsure",
                "fingerprint",
                "searched",
                name="matchcandidatereason",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("reason_detail", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("found_by", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("recording_mbid", sa.Uuid(), nullable=True),
        sa.Column("recording_id", sa.Uuid(), nullable=True),
        sa.Column("track_id", sa.Uuid(), nullable=True),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("artist_credit", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("length_ms", sa.Integer(), nullable=True),
        sa.Column("release_mbid", sa.Uuid(), nullable=True),
        sa.Column("release_title", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("release_type", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("release_date", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("release_addable", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["episode_track_id"],
            ["radio_episode_track.id"],
            name=op.f("fk_match_candidate_episode_track_id_radio_episode_track"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["recording.id"],
            name=op.f("fk_match_candidate_recording_id_recording"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["track.id"],
            name=op.f("fk_match_candidate_track_id_track"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_match_candidate")),
        sa.UniqueConstraint(
            "episode_track_id",
            "recording_mbid",
            name=op.f("uq_match_candidate_episode_track_id_recording_mbid"),
        ),
    )
    op.create_index(
        op.f("ix_match_candidate_recording_id"), "match_candidate", ["recording_id"], unique=False
    )
    op.create_index(op.f("ix_match_candidate_state"), "match_candidate", ["state"], unique=False)
    op.create_index(
        op.f("ix_match_candidate_track_id"), "match_candidate", ["track_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_match_candidate_track_id"), table_name="match_candidate")
    op.drop_index(op.f("ix_match_candidate_state"), table_name="match_candidate")
    op.drop_index(op.f("ix_match_candidate_recording_id"), table_name="match_candidate")
    op.drop_table("match_candidate")
