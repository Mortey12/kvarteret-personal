"""Skiftlista: whether a volunteer takes training shifts for a place kind.

On from the start for every row, because most skiftledere train others today; a volunteer, or a
leader for them, turns it off.

Revision ID: 20261207_1200
Revises: 20261204_1200
"""

from alembic import op
import sqlalchemy as sa

revision = "20261207_1200"
down_revision = "20261204_1200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "volunteer_qualifications",
        sa.Column("takes_trainees", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("volunteer_qualifications", "takes_trainees")
