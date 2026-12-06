from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.domain.qualifications.tables import PlaceKind, QualificationStatus

__all__ = ["Actor", "PlaceKind", "Qualification", "QualificationStatus"]


@dataclass(frozen=True, slots=True)
class Actor:
    """Who makes a change: an Admin, or a Gruppeadmin acting for the groups they manage."""

    auth_user_id: UUID
    is_admin: bool


@dataclass(frozen=True, slots=True)
class Qualification:
    qualification_id: int
    volunteer_id: int
    group_id: int
    place_kind: PlaceKind
    status: QualificationStatus
    # Takes training shifts for this place kind; only counts when approved.
    takes_trainees: bool = True
