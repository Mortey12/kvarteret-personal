"""Skiftlista: volunteer qualifications, which place kinds a volunteer may take in a group.

Schema only. Verv are copied into qualifications by a separate one-off script in a later PR.

Revision ID: 20261203_1200
Revises: 20261025_1200
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261203_1200"
down_revision = "20261025_1200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "volunteer_qualifications",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "volunteer_id",
            sa.BigInteger(),
            sa.ForeignKey("public.volunteer_records.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("public.groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("place_kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("set_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "volunteer_id",
            "group_id",
            "place_kind",
            name="volunteer_qualifications_volunteer_group_kind_key",
        ),
        sa.CheckConstraint(
            "place_kind IN ('skiftleder', 'skjenker', 'kokk')",
            name="volunteer_qualifications_place_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('in_training', 'approved')",
            name="volunteer_qualifications_status_valid",
        ),
        schema="public",
    )
    op.create_index(
        "volunteer_qualifications_group_idx",
        "volunteer_qualifications",
        ["group_id"],
        schema="public",
    )
    op.execute("ALTER TABLE public.volunteer_qualifications ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.volunteer_qualifications FROM PUBLIC, anon, authenticated")


def downgrade() -> None:
    op.drop_index(
        "volunteer_qualifications_group_idx", table_name="volunteer_qualifications", schema="public"
    )
    op.drop_table("volunteer_qualifications", schema="public")
