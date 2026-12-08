"""What the shifts service takes and returns."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import StrEnum
from uuid import UUID

from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import ShiftsError, ShiftWarning
from app.domain.shifts.rules import MissingCourse
from app.domain.shifts.tables import WeekState, WishAnswer


@dataclass(frozen=True, slots=True)
class Actor:
    """Who calls the service: a leader (Admin, or Gruppeadmin of some groups), a volunteer acting
    for themselves, or both. ``volunteer_id`` is the caller's own volunteer profile, if any."""

    auth_user_id: UUID | None
    is_admin: bool = False
    volunteer_id: int | None = None


@dataclass(frozen=True, slots=True)
class GroupRef:
    group_id: int
    name: str


@dataclass(frozen=True, slots=True)
class GroupSettings:
    group_id: int
    enabled: bool
    # Whose members make up the pool: this group and the groups below it. None: the group itself.
    pool_group_id: int | None
    # Finished shifts someone in training does before a leader approves them.
    training_shifts_needed: int = 3


@dataclass(frozen=True, slots=True)
class PlacementView:
    placement_id: int
    place_id: int
    volunteer_id: int
    name: str
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool
    absence_message: str | None
    wish: WishAnswer | None
    warnings: list[ShiftWarning] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PlaceView:
    place_id: int
    place_kind: PlaceKind
    position: int
    placements: list[PlacementView]


@dataclass(frozen=True, slots=True)
class WishCounts:
    """Answers from the pool for one shift. A week off counts as cannot."""

    want: int = 0
    can: int = 0
    cannot: int = 0
    unanswered: int = 0


@dataclass(frozen=True, slots=True)
class ShiftView:
    shift_id: int
    group_id: int
    title: str
    venue: str
    starts_at: datetime
    ends_at: datetime
    cancelled: bool
    places: list[PlaceView]
    wish_counts: WishCounts
    warnings: list[ShiftWarning]
    # Who asked for the shift after the week was published and is not on it.
    requested_by: list[int] = field(default_factory=list)
    # The title in English. None: use the title.
    title_en: str | None = None


@dataclass(frozen=True, slots=True)
class Week:
    group_id: int
    week_start: date
    state: WeekState
    shifts: list[ShiftView]
    # Sent back with a change, so it is refused if someone else changed the week in between.
    version: int = 0
    changed_after_publish_at: datetime | None = None
    changed_after_publish_by: UUID | None = None


@dataclass(frozen=True, slots=True)
class WeekStatus:
    """One week in the strip at the top of the board."""

    week_start: date
    state: WeekState
    changed_after_publish: bool
    # Set after publishing or unpublishing: the week's new version.
    version: int | None = None


class AnswerStatus(StrEnum):
    """How far a volunteer has come with answering for the week's shifts."""

    NOT_ANSWERED = "not_answered"
    STARTED = "started"
    DONE = "done"
    # Not answered, and not expected to: someone from another bar of the pool, or a board member
    # who does not work in this bar.
    NOT_EXPECTED = "not_expected"


@dataclass(frozen=True, slots=True)
class TrainingProgress:
    """"opplæring 2/3": finished shifts on the place kind since training started."""

    place_kind: PlaceKind
    done: int
    required: int

    @property
    def ready(self) -> bool:
        return self.done >= self.required


@dataclass(frozen=True, slots=True)
class PoolMember:
    volunteer_id: int
    name: str
    member_of: int
    qualifications: dict[PlaceKind, QualificationStatus]
    shifts_this_week: int
    shifts_this_month: int
    # Planned minutes this week, partial times counted.
    minutes_this_week: int
    # Days this week with a shift in any group.
    busy_days: list[date]
    answer_status: AnswerStatus
    training: list[TrainingProgress]
    # Answer per shift in the week, after the weekday answer is applied.
    wishes: dict[int, WishAnswer]
    week_off: bool
    week_note: str | None
    # Set while their application is on trial: a leader must give them a trial shift.
    trial: TrialInfo | None = None
    # Required courses for the group they have no valid completion of this week. A leader may
    # place them anyway only where the course allows it.
    missing_courses: list[MissingCourse] = field(default_factory=list)
    # The place kinds they are approved for and take training shifts for.
    trains: list[PlaceKind] = field(default_factory=list)
    # For a board member (a verv in the pool group itself): the bars they work in. None for
    # everyone else.
    work_bars: list[int] | None = None


@dataclass(frozen=True, slots=True)
class WorkBars:
    """The bars a board member may work in, and those they chose."""

    choices: list[GroupRef]
    chosen: list[int]


@dataclass(frozen=True, slots=True)
class TrialInfo:
    ends_on: date
    # Whether they hold a place, not reported absent, on a shift since the trial started.
    has_trial_shift: bool


@dataclass(frozen=True, slots=True)
class Suggestion:
    """One place the engine suggests for one volunteer. The reason is data: their answer and
    how many shifts they have had this semester. Nothing is placed."""

    place_id: int
    shift_id: int
    volunteer_id: int
    answer: WishAnswer
    shifts_so_far: int
    # "trainee" or "trainer" on a training shift, otherwise None.
    role: str | None = None


@dataclass(frozen=True, slots=True)
class Placement:
    placement_id: int
    place_id: int
    shift_id: int
    volunteer_id: int
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool
    # The week's version after the change, for the leader's next change.
    week_version: int | None = None


@dataclass(frozen=True, slots=True)
class PlacementResult:
    placement: Placement
    warnings: list[ShiftWarning]


@dataclass(frozen=True, slots=True)
class CheckResult:
    refusals: list[ShiftsError]
    warnings: list[ShiftWarning]


@dataclass(frozen=True, slots=True)
class FreePlace:
    """The free places of one kind on one shift, as one row. ``place_id`` is the first free one,
    the one to take; the rules are the same for all of them, so they are checked once."""

    place_id: int
    place_kind: PlaceKind
    shift_id: int
    group_id: int
    title: str
    venue: str
    starts_at: datetime
    ends_at: datetime
    free: int = 1
    # Why the volunteer may not take one now. Empty: they may.
    refusals: list[ShiftsError] = field(default_factory=list)
    # "take": they may take it. "request": they may ask for the shift (a "want" a leader sees),
    # because they lack a qualification or course, are on trial, or it is another bar. None:
    # neither, for example too young or already busy then.
    action: str | None = None
    # Whether they have asked for the shift already.
    requested: bool = False
    # The title in English. None: use the title.
    title_en: str | None = None


class TrainingRole(StrEnum):
    TRAINER = "trainer"
    TRAINEE = "trainee"


@dataclass(frozen=True, slots=True)
class TrainingPartner:
    name: str
    place_kind: PlaceKind


@dataclass(frozen=True, slots=True)
class OwnTraining:
    """A training shift as one volunteer sees it: whom they train, or who trains them. A trainee's
    list is empty when nobody on the shift takes their kind of trainee; the leader sees a
    warning about that."""

    role: TrainingRole
    people: tuple[TrainingPartner, ...]


@dataclass(frozen=True, slots=True)
class OwnPlacement:
    placement_id: int
    place_kind: PlaceKind
    shift_id: int
    group_id: int
    title: str
    venue: str
    starts_at: datetime
    ends_at: datetime
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool
    training: OwnTraining | None = None
    # The title in English. None: use the title.
    title_en: str | None = None


@dataclass(frozen=True, slots=True)
class WishItem:
    shift_id: int
    group_id: int
    title: str
    starts_at: datetime
    ends_at: datetime
    answer: WishAnswer | None
    # The title in English. None: use the title.
    title_en: str | None = None


@dataclass(frozen=True, slots=True)
class Template:
    template_id: int | None
    group_id: int
    venue_id: int
    title: str
    weekday: int
    start_time: time
    end_time: time
    active: bool
    places: list[PlaceKind]
    # The title in English. None: use the title.
    title_en: str | None = None


@dataclass(frozen=True, slots=True)
class ClosedPeriod:
    period_id: int
    group_id: int
    starts_on: date
    ends_on: date
    label: str


@dataclass(frozen=True, slots=True)
class GenerateResult:
    # (template id, date) for each shift.
    created: list[tuple[int, date]]
    skipped: list[tuple[int, date]]
    blocked: list[tuple[int, date]]
