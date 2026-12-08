"""Skiftlista: an English title for shifts, beside the Norwegian one.

Optional. A shift copies it from its template, as it copies the title. Without one, English pages
show the title.

Revision ID: 20261208_1200
Revises: 20261207_1200
"""

from alembic import op
import sqlalchemy as sa

revision = "20261208_1200"
down_revision = "20261207_1200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("shift_templates", sa.Column("title_en", sa.Text(), nullable=True))
    op.add_column("shifts", sa.Column("title_en", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("shifts", "title_en")
    op.drop_column("shift_templates", "title_en")
