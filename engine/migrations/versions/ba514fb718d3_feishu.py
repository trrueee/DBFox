"""Session-specific Feishu grants and message receipts."""

from alembic import op
import sqlalchemy as sa

revision = "ba514fb718d3"
down_revision = "ee6b85c94f71"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "feishu_links",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "session_id",
            sa.String,
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            unique=True,
            nullable=False,
        ),
        sa.Column("app", sa.String, unique=True, nullable=False),
        sa.Column("origin", sa.String, nullable=False),
        sa.Column("settings", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False),
        sa.Column("since", sa.Float, nullable=False),
    )
    op.create_table(
        "feishu_exchanges",
        sa.Column(
            "link_id", sa.String, sa.ForeignKey("feishu_links.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("key", sa.String, primary_key=True),
        sa.Column("run_id", sa.String),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("body", sa.Text),
        sa.Column("created", sa.Float, nullable=False),
    )
    op.create_index("ix_feishu_pending", "feishu_exchanges", ["link_id", "state"])


def downgrade():
    op.drop_table("feishu_exchanges")
    op.drop_table("feishu_links")
