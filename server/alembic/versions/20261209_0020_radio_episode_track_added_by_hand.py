"""add radio_episode_track.added_by_hand: entries written by hand through the API, which
imports of the episode keep

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-09

Entries so far are all the stations' (false).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "radio_episode_track",
        sa.Column("added_by_hand", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.alter_column("radio_episode_track", "added_by_hand", server_default=None)


def downgrade() -> None:
    op.drop_column("radio_episode_track", "added_by_hand")
