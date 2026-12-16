"""Persist the native Pi session tree increment alongside each product turn."""

from alembic import op
import sqlalchemy as sa

revision = "8c1f0a7d45be"
down_revision = "3de6847f51b2"


def upgrade() -> None:
    op.add_column("agent_turns", sa.Column("pi_entries_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_turns", "pi_entries_json")
