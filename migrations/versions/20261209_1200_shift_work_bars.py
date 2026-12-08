"""Skiftlista: the bars a board member works in.

A board member's verv is in Skjenkegruppen, not in a bar. They choose the bars they work in, or a
leader does for them; there they are expected to answer wishes like the bar's own members.

Revision ID: 20261209_1200
Revises: 20261208_1200
"""

from alembic import op
import sqlalchemy as sa

revision = "20261209_1200"
down_revision = "20261208_1200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shift_work_bars",
        sa.Column(
            "volunteer_id",
            sa.BigInteger(),
            sa.ForeignKey("public.volunteer_records.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("public.groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("shift_work_bars", schema="public")
