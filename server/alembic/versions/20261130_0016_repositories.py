"""repositories: watch_dir → repository_state, import_job.watch_dir_id → repository,
cover_path/image_path → cover_uri/image_uri

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-30

Schema only. Repositories are configured (``ep.repositories``), so this migration cannot
know their names: watched directories carry over with their path as ``name``, and jobs
with their watch dir's path as ``repository``. A one-off script (removed once it had run;
``scripts/backfill_repository_uris.py`` in the history) then turned those paths, and every
stored file path (sources, covers, folder job inputs, proposals), into ``ep://`` URIs of
the configured repositories, for the one database that had paths.
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RENAMED_COLUMNS = [
    ("release_group", "cover_path", "cover_uri"),
    ("radio_show", "image_path", "image_uri"),
    ("radio_episode", "image_path", "image_uri"),
]


def upgrade() -> None:
    for table, old, new in _RENAMED_COLUMNS:
        op.alter_column(table, old, new_column_name=new)
    op.create_table(
        "repository_state",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repository_state")),
        sa.UniqueConstraint("name", name=op.f("uq_repository_state_name")),
    )
    op.execute(
        "INSERT INTO repository_state (id, created_at, updated_at, name, baseline_at) "
        "SELECT id, created_at, updated_at, path, baseline_at FROM watch_dir"
    )
    op.add_column(
        "import_job",
        sa.Column("repository", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )
    op.execute(
        "UPDATE import_job SET repository = watch_dir.path "
        "FROM watch_dir WHERE watch_dir.id = import_job.watch_dir_id"
    )
    op.create_index("ix_import_job_repository", "import_job", ["repository"], unique=False)
    op.drop_constraint("fk_import_job_watch_dir_id_watch_dir", "import_job", type_="foreignkey")
    op.drop_index("ix_import_job_watch_dir_id", table_name="import_job")
    op.drop_column("import_job", "watch_dir_id")
    op.drop_table("watch_dir")


def downgrade() -> None:
    op.create_table(
        "watch_dir",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("path", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_watch_dir")),
        sa.UniqueConstraint("path", name=op.f("uq_watch_dir_path")),
    )
    # Names stand in for paths (the URIs stay URIs: a downgrade is for development).
    op.execute(
        "INSERT INTO watch_dir (id, created_at, updated_at, path, enabled, baseline_at) "
        "SELECT id, created_at, updated_at, name, true, baseline_at FROM repository_state"
    )
    op.add_column("import_job", sa.Column("watch_dir_id", sa.Uuid(), nullable=True))
    op.execute(
        "UPDATE import_job SET watch_dir_id = watch_dir.id "
        "FROM watch_dir WHERE watch_dir.path = import_job.repository"
    )
    op.create_index("ix_import_job_watch_dir_id", "import_job", ["watch_dir_id"], unique=False)
    op.create_foreign_key(
        "fk_import_job_watch_dir_id_watch_dir",
        "import_job",
        "watch_dir",
        ["watch_dir_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_index("ix_import_job_repository", table_name="import_job")
    op.drop_column("import_job", "repository")
    op.drop_table("repository_state")
    for table, old, new in _RENAMED_COLUMNS:
        op.alter_column(table, new, new_column_name=old)
