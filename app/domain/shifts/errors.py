"""The 20 errors and 12 named warnings from the overview.

Errors carry data and an English message for the log, never text for the user. The API turns
the error type into a status code and text. Warnings are returned with a result, never raised.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


class ShiftsError(Exception):
    pass


class NotPermittedError(ShiftsError):
    """The actor may not do this."""


class NotFoundError(ShiftsError):
    """The thing does not exist, or the actor may not see it."""

    def __init__(self, kind: str, item_id: int) -> None:
        super().__init__(f"{kind} {item_id} was not found.")
        self.kind = kind
        self.item_id = item_id


class GroupNotEnabledError(ShiftsError):
    def __init__(self, group_id: int) -> None:
        super().__init__(f"Group {group_id} does not take part in Skiftlista.")
        self.group_id = group_id


class WeekNotPublishedError(ShiftsError):
    """A volunteer takes a place in a draft week."""


class ShiftCancelledError(ShiftsError):
    """The shift is called off."""


class ShiftStartedError(ShiftsError):
    """The shift has started."""


class PlaceTakenError(ShiftsError):
    """Someone else holds the place at those times."""


class AlreadyOnShiftError(ShiftsError):
    """The volunteer already holds a place on the shift."""


class OverlappingShiftError(ShiftsError):
    """The volunteer holds a place on another shift at the same time, in any group.

    ``unpublished`` is set for the volunteer when that shift's week is still a draft: they do not
    see the shift in their own list, so the app says why they are blocked."""

    def __init__(self, shift_id: int, *, unpublished: bool = False) -> None:
        super().__init__(f"The volunteer is already on shift {shift_id} at that time.")
        self.shift_id = shift_id
        self.unpublished = unpublished


class NotInPoolError(ShiftsError):
    """The volunteer is not in the group's pool. A leader may confirm and place them anyway."""


class NotQualifiedError(ShiftsError):
    """No qualification for the place kind, neither approved nor in training. A leader may
    confirm and place the person anyway."""

    def __init__(self, place_kind: str) -> None:
        super().__init__(f"No qualification for {place_kind}.")
        self.place_kind = place_kind


class AgeRequirementNotMetError(ShiftsError):
    """Too young for the venue, or the birth date is missing and the actor is the volunteer."""

    def __init__(self, min_age: int) -> None:
        super().__init__(f"The venue requires age {min_age}.")
        self.min_age = min_age


class PrerequisiteNotMetError(ShiftsError):
    """A required course has no valid completion. A leader may confirm and place them anyway."""

    def __init__(self, course_id: int) -> None:
        super().__init__(f"No valid completion of course {course_id}.")
        self.course_id = course_id


class ConfirmationRequiredError(ShiftsError):
    """A leader places someone the rules would refuse, but only for reasons a leader may
    confirm (qualification, course, outside the pool). Carries every reason, so the leader sees
    them all before confirming with ``override``."""

    def __init__(self, reasons: list[ShiftsError]) -> None:
        super().__init__("The leader must confirm: " + "; ".join(str(r) for r in reasons))
        self.reasons = reasons


class WeekPublishedError(ShiftsError):
    """A wish is set for a published week."""


class WeekStartedError(ShiftsError):
    """A week in progress or past is set back to draft."""


class ShiftEndedError(ShiftsError):
    """Absence is reported or withdrawn after the shift."""


class WeekChangedError(ShiftsError):
    """Someone else changed the week since the leader read it. Carries the current version."""

    def __init__(self, version: int) -> None:
        super().__init__(f"The week has changed; it is now at version {version}.")
        self.version = version


class PlaceKindNotAllowedError(ShiftsError):
    """The kind cannot be added or removed here."""


class InvalidInputError(ShiftsError):
    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"Invalid {field}: {reason}")
        self.field = field
        self.reason = reason


@dataclass(frozen=True, slots=True)
class PrerequisiteOverriddenWarning:
    """A placement a leader overrode. Clears when the completion is registered."""

    place_id: int
    volunteer_id: int
    course_id: int


@dataclass(frozen=True, slots=True)
class SkiftlederInTrainingWarning:
    """The shift's skiftleder is in training. Clears when an approved one is placed."""

    shift_id: int


@dataclass(frozen=True, slots=True)
class NoApprovedVolunteerOnShiftWarning:
    """Only people in training on the shift. Clears when an approved volunteer is placed."""

    shift_id: int


@dataclass(frozen=True, slots=True)
class NoTrainerOnShiftWarning:
    """Someone in training or on trial is on the shift, and nobody on it takes training shifts
    for that place kind. Clears when someone who does is placed on the shift."""

    shift_id: int
    place_kind: str


@dataclass(frozen=True, slots=True)
class MultipleShiftsInWeekWarning:
    """The volunteer has more than one shift that week."""

    volunteer_id: int
    week_start: date


@dataclass(frozen=True, slots=True)
class MultipleShiftsOnDayWarning:
    """The volunteer has another shift the same day. Clears when they have one that day."""

    volunteer_id: int
    day: date


class UncoveredReason(StrEnum):
    NOBODY = "nobody"
    ALONE = "alone"
    NO_SKIFTLEDER = "no_skiftleder"


@dataclass(frozen=True, slots=True)
class ShiftUncoveredWarning:
    """For a while the shift has nobody, one person alone, or no skiftleder. Clears when it is
    covered."""

    shift_id: int
    starts_at: datetime
    ends_at: datetime
    reason: UncoveredReason


@dataclass(frozen=True, slots=True)
class WishedCannotWarning:
    """A leader placed someone who answered cannot for the shift or its weekday, or who has the
    week off. Clears when the answer changes or the week off is removed."""

    place_id: int
    volunteer_id: int
    # True when it is because of an agreed week off rather than the volunteer's answer.
    week_off: bool = False


@dataclass(frozen=True, slots=True)
class NoLongerAllowedWarning:
    """Someone already placed who would now be refused, for example because a course expired or
    a verv ended. The placement stays; the leader sorts it out. Clears when the cause is gone."""

    place_id: int
    volunteer_id: int
    refusal: ShiftsError


@dataclass(frozen=True, slots=True)
class NotQualifiedWarning:
    """A leader confirmed placing someone without the qualification for the place kind. Clears
    when they are qualified."""

    place_id: int
    volunteer_id: int
    place_kind: str


@dataclass(frozen=True, slots=True)
class OutsidePoolWarning:
    """A leader confirmed placing someone from outside the group's pool."""

    place_id: int
    volunteer_id: int


@dataclass(frozen=True, slots=True)
class BirthDateMissingWarning:
    """A leader placed someone without a birth date at a venue with an age limit."""

    place_id: int
    volunteer_id: int


ShiftWarning = (
    PrerequisiteOverriddenWarning
    | SkiftlederInTrainingWarning
    | NoApprovedVolunteerOnShiftWarning
    | NoTrainerOnShiftWarning
    | MultipleShiftsInWeekWarning
    | MultipleShiftsOnDayWarning
    | ShiftUncoveredWarning
    | WishedCannotWarning
    | NoLongerAllowedWarning
    | NotQualifiedWarning
    | OutsidePoolWarning
    | BirthDateMissingWarning
)


class Severity(StrEnum):
    """Problem: the shift cannot run safely as it is. Warning: a leader should look at it."""

    PROBLEM = "problem"
    WARNING = "warning"


_PROBLEM_REASONS = (UncoveredReason.NOBODY, UncoveredReason.NO_SKIFTLEDER)


def severity(warning: ShiftWarning) -> Severity:
    if isinstance(
        warning,
        NoApprovedVolunteerOnShiftWarning
        | WishedCannotWarning
        | NoLongerAllowedWarning
        | NotQualifiedWarning
        | OutsidePoolWarning
        | PrerequisiteOverriddenWarning
        | MultipleShiftsOnDayWarning,
    ):
        return Severity.PROBLEM
    if isinstance(warning, ShiftUncoveredWarning) and warning.reason in _PROBLEM_REASONS:
        return Severity.PROBLEM
    return Severity.WARNING
