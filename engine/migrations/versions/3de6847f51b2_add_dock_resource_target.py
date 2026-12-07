"""Persist versioned resource targets on conversation Dock surfaces."""

from alembic import op
import sqlalchemy as sa

revision = "3de6847f51b2"
down_revision = "f9c0d1e2f3a4"


def upgrade() -> None:
    op.add_column("session_dock_surfaces", sa.Column("resource_target_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("session_dock_surfaces", "resource_target_json")
