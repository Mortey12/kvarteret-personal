"""Skiftlista: shifts, places, placements, wishes, weeks, templates, closed periods, settings.

Also adds ``courses.leader_may_override``: whether a leader may place someone who lacks that
course. No by default.

Revision ID: 20261204_1200
Revises: 20261203_1200
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261204_1200"
down_revision = "20261203_1200"
branch_labels = None
depends_on = None

PLACE_KINDS = "('skiftleder', 'skjenker', 'kokk')"
WISH_ANSWERS = "('want', 'can', 'cannot')"

TABLES = (
    "shift_venues",
    "shift_group_settings",
    "shift_templates",
    "shift_template_places",
    "shifts",
    "shift_places",
    "shift_placements",
    "shift_weeks",
    "shift_wishes",
    "shift_weekday_wishes",
    "shift_volunteer_weeks",
    "shift_closed_periods",
)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _updated_at() -> sa.Column:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _volunteer_id(**kwargs) -> sa.Column:
    return sa.Column(
        "volunteer_id",
        sa.BigInteger(),
        sa.ForeignKey("public.volunteer_records.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


def _group_id(**kwargs) -> sa.Column:
    return sa.Column(
        "group_id",
        sa.BigInteger(),
        sa.ForeignKey("public.groups.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


def upgrade() -> None:
    op.add_column(
        "courses",
        sa.Column("leader_may_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema="public",
    )

    op.create_table(
        "shift_venues",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("min_age", sa.SmallInteger(), nullable=True),
        _created_at(),
        schema="public",
    )
    op.create_table(
        "shift_group_settings",
        _group_id(primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "pool_group_id",
            sa.BigInteger(),
            sa.ForeignKey("public.groups.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "training_shifts_needed", sa.SmallInteger(), nullable=False, server_default="3"
        ),
        _updated_at(),
        schema="public",
    )
    op.create_table(
        "shift_templates",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        _group_id(),
        sa.Column(
            "venue_id", sa.BigInteger(), sa.ForeignKey("public.shift_venues.id"), nullable=False
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _created_at(),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="shift_templates_weekday_valid"),
        schema="public",
    )
    op.create_table(
        "shift_template_places",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "template_id",
            sa.BigInteger(),
            sa.ForeignKey("public.shift_templates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("place_kind", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            f"place_kind IN {PLACE_KINDS}", name="shift_template_places_kind_valid"
        ),
        schema="public",
    )
    op.create_table(
        "shifts",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        _group_id(),
        sa.Column(
            "template_id",
            sa.BigInteger(),
            sa.ForeignKey("public.shift_templates.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "venue_id", sa.BigInteger(), sa.ForeignKey("public.shift_venues.id"), nullable=False
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled", sa.Boolean(), nullable=False, server_default=sa.false()),
        _created_at(),
        sa.CheckConstraint("ends_at > starts_at", name="shifts_ends_after_start"),
        sa.UniqueConstraint("template_id", "starts_at", name="shifts_template_start_key"),
        schema="public",
    )
    op.create_index("shifts_group_start_idx", "shifts", ["group_id", "starts_at"], schema="public")
    op.create_table(
        "shift_places",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "shift_id",
            sa.BigInteger(),
            sa.ForeignKey("public.shifts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("place_kind", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(f"place_kind IN {PLACE_KINDS}", name="shift_places_kind_valid"),
        schema="public",
    )
    op.create_index("shift_places_shift_idx", "shift_places", ["shift_id"], schema="public")
    op.create_table(
        "shift_placements",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "place_id",
            sa.BigInteger(),
            sa.ForeignKey("public.shift_places.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _volunteer_id(),
        sa.Column("arrives_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("leaves_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("absent", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("absence_message", sa.Text(), nullable=True),
        sa.Column("placed_by", postgresql.UUID(as_uuid=True), nullable=True),
        _created_at(),
        schema="public",
    )
    op.create_index("shift_placements_place_idx", "shift_placements", ["place_id"], schema="public")
    op.create_index(
        "shift_placements_volunteer_idx", "shift_placements", ["volunteer_id"], schema="public"
    )
    op.create_table(
        "shift_weeks",
        _group_id(primary_key=True),
        sa.Column("week_start", sa.Date(), primary_key=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("changed_after_publish_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changed_after_publish_by", postgresql.UUID(as_uuid=True), nullable=True),
        _updated_at(),
        sa.CheckConstraint("state IN ('draft', 'published')", name="shift_weeks_state_valid"),
        schema="public",
    )
    op.create_table(
        "shift_wishes",
        sa.Column(
            "shift_id",
            sa.BigInteger(),
            sa.ForeignKey("public.shifts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _volunteer_id(primary_key=True),
        sa.Column("answer", sa.Text(), nullable=False),
        _updated_at(),
        sa.CheckConstraint(f"answer IN {WISH_ANSWERS}", name="shift_wishes_answer_valid"),
        schema="public",
    )
    op.create_table(
        "shift_weekday_wishes",
        _volunteer_id(primary_key=True),
        sa.Column("semester", sa.Integer(), primary_key=True),
        sa.Column("weekday", sa.SmallInteger(), primary_key=True),
        sa.Column("answer", sa.Text(), nullable=False),
        _updated_at(),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="shift_weekday_wishes_weekday_valid"),
        sa.CheckConstraint(
            f"answer IN {WISH_ANSWERS}", name="shift_weekday_wishes_answer_valid"
        ),
        schema="public",
    )
    op.create_table(
        "shift_volunteer_weeks",
        _volunteer_id(primary_key=True),
        sa.Column("week_start", sa.Date(), primary_key=True),
        sa.Column("off", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        _updated_at(),
        schema="public",
    )
    op.create_table(
        "shift_closed_periods",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        _group_id(),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        _created_at(),
        sa.CheckConstraint("ends_on >= starts_on", name="shift_closed_periods_dates_ordered"),
        schema="public",
    )

    for table_name in TABLES:
        op.execute(f"ALTER TABLE public.{table_name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table_name} FROM PUBLIC, anon, authenticated")


def downgrade() -> None:
    for table_name in reversed(TABLES):
        op.drop_table(table_name, schema="public")
    op.drop_column("courses", "leader_may_override", schema="public")
