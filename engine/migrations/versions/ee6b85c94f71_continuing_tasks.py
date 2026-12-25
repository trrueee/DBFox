"""Durable local schedules linked to the owning conversation."""

from alembic import op
import sqlalchemy as sa

revision = "ee6b85c94f71"
down_revision = "8c1f0a7d45be"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "continuing_tasks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "session_id", sa.String(), sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("due", sa.Float()),
        sa.Column("run_id", sa.String()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("progress", sa.Text(), nullable=False),
        sa.Column("notice", sa.Text()),
        sa.Column("updated", sa.Float(), nullable=False),
    )
    op.create_index("ix_continuing_due", "continuing_tasks", ["status", "due"])
    op.create_index("ix_continuing_tasks_session_id", "continuing_tasks", ["session_id"])


def downgrade():
    op.drop_table("continuing_tasks")
