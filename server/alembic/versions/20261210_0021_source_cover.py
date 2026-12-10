"""add source.cover_uri and source.cover_checked: the picture embedded in a recording's
own file, the cover of a recording on no release group

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-10

No file has been read for one yet (false): each is read the first time its recording's
cover is asked for (``GET /covers/recording/{id}``).
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "source", sa.Column("cover_uri", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
    )
    op.add_column(
        "source",
        sa.Column("cover_checked", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.alter_column("source", "cover_checked", server_default=None)


def downgrade() -> None:
    op.drop_column("source", "cover_checked")
    op.drop_column("source", "cover_uri")
