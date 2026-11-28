"""playlist_item.radio_entry_id → episode_track_id, as the row it points at is named

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-28

A pure rename: the column, its index, its foreign key and the check constraint that
names it (Postgres rewrites the constraint's expression with the column).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (old, new) names, in upgrade order.
_RENAMES = [
    ("radio_entry_id", "episode_track_id"),
    ("ix_playlist_item_radio_entry_id", "ix_playlist_item_episode_track_id"),
    (
        "fk_playlist_item_radio_entry_id_radio_episode_track",
        "fk_playlist_item_episode_track_id_radio_episode_track",
    ),
    ("ck_playlist_item_recording_or_radio_entry", "ck_playlist_item_recording_or_episode_track"),
]


def _rename(column: tuple[str, str], index: tuple[str, str], *constraints: tuple[str, str]) -> None:
    op.alter_column("playlist_item", column[0], new_column_name=column[1])
    op.execute(f"ALTER INDEX {index[0]} RENAME TO {index[1]}")
    for old, new in constraints:
        op.execute(f"ALTER TABLE playlist_item RENAME CONSTRAINT {old} TO {new}")


def upgrade() -> None:
    _rename(*_RENAMES)


def downgrade() -> None:
    _rename(*[(new, old) for old, new in _RENAMES])
