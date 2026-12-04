"""add durable session_dock_surfaces and active_dock_surface_key

Revision ID: f9c0d1e2f3a4
Revises: 2c9d0e1f4a55
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "f9c0d1e2f3a4"
down_revision: str | None = "2c9d0e1f4a55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_sessions") as batch_op:
        batch_op.add_column(sa.Column("active_dock_surface_key", sa.String(), nullable=True))

    op.create_table(
        "session_dock_surfaces",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("surface_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=True),
        sa.Column("target_url", sa.String(), nullable=True),
        sa.Column("state_json", sa.Text(), nullable=True),
        sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_preview", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("order_index", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "surface_key", name="uq_session_dock_surface_key"),
    )
    op.create_index("ix_session_dock_surfaces_session_order", "session_dock_surfaces", ["session_id", "order_index"])


def downgrade() -> None:
    op.drop_index("ix_session_dock_surfaces_session_order", table_name="session_dock_surfaces")
    op.drop_table("session_dock_surfaces")
    with op.batch_alter_table("agent_sessions") as batch_op:
        batch_op.drop_column("active_dock_surface_key")
