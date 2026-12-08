"""Tables owned by the shifts module (Skiftlista).

A template is the weekly pattern ("Stjernesalen, Friday 20:00-03:00, one skiftleder and three
skjenkere"). Shifts are the dated sessions generated from it. A place is room for exactly one
person on a shift; a placement is one volunteer holding one place.

``WishAnswer`` and ``WeekState`` live here, next to the columns they describe, because other
modules may import this file and nothing else from the module.
"""

from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Table,
    Text,
    Time,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import UUID

from app.db.metadata import public_metadata
from app.domain.qualifications.tables import PlaceKind


class WishAnswer(StrEnum):
    WANT = "want"
    CAN = "can"
    CANNOT = "cannot"


class WeekState(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


def _one_of(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(str(v)) for v in values)})"


def _created_at() -> Column:
    return Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now())


def _volunteer_id(**kwargs) -> Column:
    return Column(
        "volunteer_id",
        BigInteger,
        ForeignKey("public.volunteer_records.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


def _group_id(**kwargs) -> Column:
    return Column(
        "group_id",
        BigInteger,
        ForeignKey("public.groups.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


# The room. Carries the age limit.
shift_venues = Table(
    "shift_venues",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    Column("name", Text, nullable=False, unique=True),
    Column("min_age", SmallInteger),
    _created_at(),
)

# Whether a group takes part, and whose members it may place.
shift_group_settings = Table(
    "shift_group_settings",
    public_metadata,
    _group_id(primary_key=True),
    Column("enabled", Boolean, nullable=False, server_default=false()),
    # The pool is the members of this group and of the groups below it. Empty: the group itself.
    Column("pool_group_id", BigInteger, ForeignKey("public.groups.id", ondelete="SET NULL")),
    # Finished shifts someone in training does before a leader approves them.
    Column("training_shifts_needed", SmallInteger, nullable=False, server_default="3"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

shift_templates = Table(
    "shift_templates",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    _group_id(),
    Column("venue_id", BigInteger, ForeignKey("public.shift_venues.id"), nullable=False),
    Column("title", Text, nullable=False),
    # The title in English, for those who use Skiftlista in English. Empty: the title is used.
    Column("title_en", Text),
    # 0 = Monday ... 6 = Sunday, like date.weekday().
    Column("weekday", SmallInteger, nullable=False),
    Column("start_time", Time, nullable=False),
    # An end time at or before the start time means the shift ends after midnight.
    Column("end_time", Time, nullable=False),
    Column("active", Boolean, nullable=False, server_default=true()),
    _created_at(),
    CheckConstraint("weekday BETWEEN 0 AND 6", name="shift_templates_weekday_valid"),
)

shift_template_places = Table(
    "shift_template_places",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    Column(
        "template_id",
        BigInteger,
        ForeignKey("public.shift_templates.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("place_kind", Text, nullable=False),
    Column("position", SmallInteger, nullable=False),
    CheckConstraint(_one_of("place_kind", PlaceKind), name="shift_template_places_kind_valid"),
)

shifts = Table(
    "shifts",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    _group_id(),
    Column("template_id", BigInteger, ForeignKey("public.shift_templates.id", ondelete="SET NULL")),
    Column("venue_id", BigInteger, ForeignKey("public.shift_venues.id"), nullable=False),
    Column("title", Text, nullable=False),
    # The title in English, for those who use Skiftlista in English. Empty: the title is used.
    Column("title_en", Text),
    Column("starts_at", DateTime(timezone=True), nullable=False),
    Column("ends_at", DateTime(timezone=True), nullable=False),
    Column("cancelled", Boolean, nullable=False, server_default=false()),
    _created_at(),
    CheckConstraint("ends_at > starts_at", name="shifts_ends_after_start"),
    # One generated shift per template and start, so generating twice adds nothing.
    UniqueConstraint("template_id", "starts_at", name="shifts_template_start_key"),
    Index("shifts_group_start_idx", "group_id", "starts_at"),
)

# Room for one person at a time on a shift.
shift_places = Table(
    "shift_places",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    Column("shift_id", BigInteger, ForeignKey("public.shifts.id", ondelete="CASCADE"), nullable=False),
    Column("place_kind", Text, nullable=False),
    Column("position", SmallInteger, nullable=False),
    CheckConstraint(_one_of("place_kind", PlaceKind), name="shift_places_kind_valid"),
    Index("shift_places_shift_idx", "shift_id"),
)

# One volunteer holding one place. An absent holder stays responsible until someone else takes
# the place, and is then removed. ``arrives_at`` and ``leaves_at`` are set by a leader when the
# volunteer covers only part of the shift; empty means the whole shift. Several placements can
# share a place one after the other; the service keeps their times from overlapping.
shift_placements = Table(
    "shift_placements",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    Column(
        "place_id",
        BigInteger,
        ForeignKey("public.shift_places.id", ondelete="CASCADE"),
        nullable=False,
    ),
    _volunteer_id(),
    Column("arrives_at", DateTime(timezone=True)),
    Column("leaves_at", DateTime(timezone=True)),
    Column("absent", Boolean, nullable=False, server_default=false()),
    # Only for the leaders.
    Column("absence_message", Text),
    Column("placed_by", UUID(as_uuid=True)),
    _created_at(),
    Index("shift_placements_place_idx", "place_id"),
    Index("shift_placements_volunteer_idx", "volunteer_id"),
)

# One group's week, Monday to Sunday. No row: draft.
shift_weeks = Table(
    "shift_weeks",
    public_metadata,
    _group_id(primary_key=True),
    # The Monday, Oslo time.
    Column("week_start", Date, primary_key=True),
    Column("state", Text, nullable=False),
    # Goes up on every change to the week, so two leaders cannot overwrite each other unknowingly.
    Column("version", Integer, nullable=False, server_default="0"),
    # Set when a leader changes a published week; cleared when it is published again.
    Column("changed_after_publish_at", DateTime(timezone=True)),
    Column("changed_after_publish_by", UUID(as_uuid=True)),
    # When the week was published; cleared when it is set back to draft. A "want" a volunteer
    # sets after this is them asking for the shift.
    Column("published_at", DateTime(timezone=True)),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(_one_of("state", WeekState), name="shift_weeks_state_valid"),
)

shift_wishes = Table(
    "shift_wishes",
    public_metadata,
    Column(
        "shift_id",
        BigInteger,
        ForeignKey("public.shifts.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    _volunteer_id(primary_key=True),
    Column("answer", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(_one_of("answer", WishAnswer), name="shift_wishes_answer_valid"),
)

# A volunteer's default answer for a weekday in a semester. A wish for one shift wins over it.
shift_weekday_wishes = Table(
    "shift_weekday_wishes",
    public_metadata,
    _volunteer_id(primary_key=True),
    Column("semester", Integer, primary_key=True),
    Column("weekday", SmallInteger, primary_key=True),
    Column("answer", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("weekday BETWEEN 0 AND 6", name="shift_weekday_wishes_weekday_valid"),
    CheckConstraint(_one_of("answer", WishAnswer), name="shift_weekday_wishes_answer_valid"),
)

# A volunteer's week: "fri" agreed with a leader, and a comment from the volunteer or a leader,
# such as an exam. Only leaders see the comment. Applies in every group.
shift_volunteer_weeks = Table(
    "shift_volunteer_weeks",
    public_metadata,
    _volunteer_id(primary_key=True),
    # The Monday, Oslo time.
    Column("week_start", Date, primary_key=True),
    # Only a leader sets this. The volunteer counts as having answered cannot for the whole week.
    Column("off", Boolean, nullable=False, server_default=false()),
    Column("note", Text),
    Column("updated_by", UUID(as_uuid=True)),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# The bars a board member works in: someone whose verv is in a bar's pool group itself, such as
# the board in Skjenkegruppen. There they are expected to answer wishes as the bar's own members
# are; elsewhere their missing answer counts as not expected. Gives no verv or penguin points.
shift_work_bars = Table(
    "shift_work_bars",
    public_metadata,
    _volunteer_id(primary_key=True),
    _group_id(primary_key=True),
    _created_at(),
)

# Periods when a group has no shifts. Generating skips every date from starts_on to ends_on.
shift_closed_periods = Table(
    "shift_closed_periods",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    _group_id(),
    Column("starts_on", Date, nullable=False),
    Column("ends_on", Date, nullable=False),
    Column("label", Text, nullable=False),
    _created_at(),
    CheckConstraint("ends_on >= starts_on", name="shift_closed_periods_dates_ordered"),
)
