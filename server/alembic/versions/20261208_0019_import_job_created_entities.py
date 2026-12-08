"""add import_job.created_entities: the artists, release groups and loose recordings
the last apply created, to go to from the job

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08

Earlier jobs have none (``[]``): which rows they created is not known.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "import_job",
        sa.Column(
            "created_entities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("import_job", "created_entities")
