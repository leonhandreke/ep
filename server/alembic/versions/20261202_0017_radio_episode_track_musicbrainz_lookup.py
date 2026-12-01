"""radio_episode_track.musicbrainz_lookup(_detail): the outcome of the last MusicBrainz lookup

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-02

Entries imported before have none (null, ""): the next import of their episode records it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "radio_episode_track",
        sa.Column(
            "musicbrainz_lookup",
            sa.Enum(
                "in_library",
                "not_searchable",
                "unavailable",
                "no_hits",
                "rejected",
                "no_album",
                "album",
                name="musicbrainzlookup",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "radio_episode_track",
        sa.Column("musicbrainz_lookup_detail", sa.String(), server_default="", nullable=False),
    )
    op.alter_column("radio_episode_track", "musicbrainz_lookup_detail", server_default=None)


def downgrade() -> None:
    op.drop_column("radio_episode_track", "musicbrainz_lookup_detail")
    op.drop_column("radio_episode_track", "musicbrainz_lookup")
