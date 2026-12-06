"""Tables owned by the qualifications module.

``PlaceKind`` and ``QualificationStatus`` live here, next to the column they describe, because
other modules may import this file and nothing else from the module.
"""

from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Table,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import UUID

from app.db.metadata import public_metadata


class PlaceKind(StrEnum):
    """What a place on a shift is for."""

    SKIFTLEDER = "skiftleder"
    SKJENKER = "skjenker"
    KOKK = "kokk"


class QualificationStatus(StrEnum):
    IN_TRAINING = "in_training"
    APPROVED = "approved"


def _one_of(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


# A volunteer's standing for one place kind in one group: in training, or approved.
volunteer_qualifications = Table(
    "volunteer_qualifications",
    public_metadata,
    Column("id", BigInteger, primary_key=True),
    Column(
        "volunteer_id",
        BigInteger,
        ForeignKey("public.volunteer_records.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "group_id",
        BigInteger,
        ForeignKey("public.groups.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("place_kind", Text, nullable=False),
    Column("status", Text, nullable=False),
    # Whether the volunteer takes training shifts for this place kind: as skiftleder, training a
    # skiftleder; as skjenker or kokk, training new members. Only counts on approved rows. On
    # from the start; the volunteer, or a leader for them, turns it off.
    Column("takes_trainees", Boolean, nullable=False, server_default=true()),
    # Auth user who last set the row.
    Column("set_by", UUID(as_uuid=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint(
        "volunteer_id",
        "group_id",
        "place_kind",
        name="volunteer_qualifications_volunteer_group_kind_key",
    ),
    CheckConstraint(
        _one_of("place_kind", PlaceKind), name="volunteer_qualifications_place_kind_valid"
    ),
    CheckConstraint(
        _one_of("status", QualificationStatus), name="volunteer_qualifications_status_valid"
    ),
    Index("volunteer_qualifications_group_idx", "group_id"),
)
