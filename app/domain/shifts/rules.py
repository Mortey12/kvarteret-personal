"""Pure placement rules. No database: the service loads the facts and passes them in."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import (
    AgeRequirementNotMetError,
    AlreadyOnShiftError,
    BirthDateMissingWarning,
    InvalidInputError,
    MultipleShiftsInWeekWarning,
    MultipleShiftsOnDayWarning,
    NoApprovedVolunteerOnShiftWarning,
    NoTrainerOnShiftWarning,
    NotInPoolError,
    NotPermittedError,
    NotQualifiedError,
    NotQualifiedWarning,
    OutsidePoolWarning,
    OverlappingShiftError,
    PlaceTakenError,
    PrerequisiteNotMetError,
    PrerequisiteOverriddenWarning,
    ShiftCancelledError,
    ShiftStartedError,
    ShiftUncoveredWarning,
    ShiftsError,
    ShiftWarning,
    SkiftlederInTrainingWarning,
    UncoveredReason,
    WeekNotPublishedError,
    WishedCannotWarning,
)
from app.domain.shifts.tables import WeekState, WishAnswer

OSLO = ZoneInfo("Europe/Oslo")
# A course completion counts for this many semesters, the one it was taken in included.
COURSE_VALID_SEMESTERS = 4
# Every shift and template has room for at least two people, so nobody is planned alone.
MIN_PLACES = 2


@dataclass(frozen=True, slots=True)
class MissingCourse:
    course_id: int
    # For the leader page; the rules only use the id.
    name: str = ""


@dataclass(frozen=True, slots=True)
class TimeSpan:
    """When a volunteer is on a shift: the whole shift, or the part they cover."""

    shift_id: int
    starts_at: datetime
    ends_at: datetime

    def overlaps(self, other: TimeSpan) -> bool:
        return self.starts_at < other.ends_at and other.starts_at < self.ends_at

    def day(self) -> date:
        return self.starts_at.astimezone(OSLO).date()


@dataclass(frozen=True, slots=True)
class Holding:
    """One placement on a place: who, when, and whether they reported absence."""

    volunteer_id: int
    span: TimeSpan
    absent: bool = False


@dataclass(frozen=True, slots=True)
class PlacementFacts:
    """Everything the rules need to decide one placement."""

    place_id: int
    place_kind: PlaceKind
    volunteer_id: int
    by_leader: bool
    now: datetime
    # When the volunteer would be on the shift: the whole shift, or the part a leader set.
    # A volunteer acting alone always gets the whole shift.
    span: TimeSpan
    shift_cancelled: bool
    week_state: WeekState
    # The placements already on this place. Several people can share a place one after the other.
    holdings: tuple[Holding, ...]
    # Whether the volunteer holds another place on the same shift.
    on_shift_already: bool
    in_pool: bool
    qualification: QualificationStatus | None
    venue_min_age: int | None
    birth_date: date | None
    missing_courses: tuple[MissingCourse, ...] = ()
    # The volunteer's other placements, in any group, that are not absent: at least those from the
    # day before the week to the day after it.
    other_spans: tuple[TimeSpan, ...] = ()
    # The volunteer's answer for this shift, or for its weekday when there is none.
    wish: WishAnswer | None = None
    # A week off agreed with a leader counts as cannot for every shift that week.
    week_off: bool = False
    # On trial for the shift's group: a leader places them, they never take a place themselves.
    on_trial: bool = False


# Refusals a leader may confirm: the placement is then made, with a red warning instead. Every
# other refusal stays, for leaders too: the place is taken, the person is already on the shift or
# on another shift at the same time, too young for the venue, or the shift is called off.
CONFIRMABLE = (NotQualifiedError, PrerequisiteNotMetError, NotInPoolError)


@dataclass(slots=True)
class Check:
    refusals: list[ShiftsError] = field(default_factory=list)
    warnings: list[ShiftWarning] = field(default_factory=list)

    def only_confirmable(self) -> bool:
        """Whether there are refusals and a leader may confirm every one of them."""
        return bool(self.refusals) and all(isinstance(r, CONFIRMABLE) for r in self.refusals)


def check_placement(facts: PlacementFacts, *, override: bool = False) -> Check:
    """Refusals and warnings for placing ``facts.volunteer_id`` on ``facts.place_id``.

    ``override`` is a leader confirming: the refusals in ``CONFIRMABLE`` (no qualification for
    the place kind, a missing course, outside the pool) become red warnings. Volunteers never
    override.
    """
    check = Check()
    if facts.shift_cancelled:
        check.refusals.append(ShiftCancelledError())
    if not facts.by_leader:
        if facts.week_state is not WeekState.PUBLISHED:
            check.refusals.append(WeekNotPublishedError())
        if facts.now >= facts.span.starts_at:
            check.refusals.append(ShiftStartedError())
        if facts.on_trial:
            check.refusals.append(NotPermittedError("Someone on trial is placed by a leader."))
    # An absent holder does not block the place: they are replaced for the overlapping time.
    if any(not h.absent and h.span.overlaps(facts.span) for h in facts.holdings):
        check.refusals.append(PlaceTakenError())
    if facts.on_shift_already:
        check.refusals.append(AlreadyOnShiftError())
    others = [s for s in facts.other_spans if s.shift_id != facts.span.shift_id]
    overlapping = [s for s in others if s.overlaps(facts.span)]
    if overlapping:
        check.refusals.append(OverlappingShiftError(overlapping[0].shift_id))
    elif any(s.day() == facts.span.day() for s in others):
        check.warnings.append(MultipleShiftsOnDayWarning(facts.volunteer_id, facts.span.day()))
    monday = week_start(facts.span.day())
    if any(week_start(s.day()) == monday for s in others):
        check.warnings.append(MultipleShiftsInWeekWarning(facts.volunteer_id, monday))
    # Taking the place yourself replaces a "cannot" (the service sets the answer to "want").
    if facts.by_leader and (facts.week_off or facts.wish is WishAnswer.CANNOT):
        check.warnings.append(
            WishedCannotWarning(facts.place_id, facts.volunteer_id, week_off=facts.week_off)
        )
    confirmed = override and facts.by_leader
    if not facts.in_pool:
        if confirmed:
            check.warnings.append(OutsidePoolWarning(facts.place_id, facts.volunteer_id))
        else:
            check.refusals.append(NotInPoolError())
    if facts.qualification is None:
        if confirmed:
            check.warnings.append(
                NotQualifiedWarning(facts.place_id, facts.volunteer_id, facts.place_kind.value)
            )
        else:
            check.refusals.append(NotQualifiedError(facts.place_kind.value))
    _check_age(facts, check)
    for course in facts.missing_courses:
        if confirmed:
            check.warnings.append(
                PrerequisiteOverriddenWarning(facts.place_id, facts.volunteer_id, course.course_id)
            )
        else:
            check.refusals.append(PrerequisiteNotMetError(course.course_id))
    return check


def _check_age(facts: PlacementFacts, check: Check) -> None:
    if facts.venue_min_age is None:
        return
    if facts.birth_date is None:
        if facts.by_leader:
            check.warnings.append(BirthDateMissingWarning(facts.place_id, facts.volunteer_id))
        else:
            check.refusals.append(AgeRequirementNotMetError(facts.venue_min_age))
        return
    # The age on the day they arrive, which a leader may have set after midnight.
    if age_on(facts.birth_date, facts.span.day()) < facts.venue_min_age:
        check.refusals.append(AgeRequirementNotMetError(facts.venue_min_age))


def partial_span(
    shift: TimeSpan, arrives_at: datetime | None, leaves_at: datetime | None
) -> TimeSpan:
    """The part of ``shift`` a volunteer covers. Raises ``InvalidInputError`` outside the shift."""
    starts_at = arrives_at or shift.starts_at
    ends_at = leaves_at or shift.ends_at
    if not shift.starts_at <= starts_at < ends_at <= shift.ends_at:
        raise InvalidInputError("times", "must be inside the shift, arriving before leaving")
    return TimeSpan(shift.shift_id, starts_at, ends_at)


def age_on(birth_date: date, day: date) -> int:
    had_birthday = (day.month, day.day) >= (birth_date.month, birth_date.day)
    return day.year - birth_date.year - (0 if had_birthday else 1)


def course_is_valid(completed_semester: int, current_semester: int) -> bool:
    """Semester codes are year * 10 + 1 for spring, + 2 for autumn."""
    return 0 <= _semester_index(current_semester) - _semester_index(completed_semester) < (
        COURSE_VALID_SEMESTERS
    )


def _semester_index(code: int) -> int:
    return (code // 10) * 2 + (code % 10)


@dataclass(frozen=True, slots=True)
class Holder:
    """Someone on a shift: the place they hold and their status for it, the place kinds they are
    approved for, and the place kinds they take training shifts for."""

    place_kind: PlaceKind
    status: QualificationStatus
    approved: frozenset[PlaceKind] = frozenset()
    trains: frozenset[PlaceKind] = frozenset()

    def approved_for(self, kind: PlaceKind) -> bool:
        return kind in self.approved or (
            kind is self.place_kind and self.status is QualificationStatus.APPROVED
        )


def shift_warnings(shift_id: int, holders: list[Holder]) -> list[ShiftWarning]:
    """Warnings about who is on a shift, from the places that are held.

    A skiftleder in training holds the skiftleder place, and the approved skiftleder who trains
    them holds an ordinary place; so the warning clears with an approved skiftleder anywhere on
    the shift. Anyone in training or on trial needs someone on the shift who takes training
    shifts for their place kind.
    """
    if not holders:
        return []
    warnings: list[ShiftWarning] = []
    sl = PlaceKind.SKIFTLEDER
    trainee_skiftleder = any(
        h.place_kind is sl and h.status is QualificationStatus.IN_TRAINING for h in holders
    )
    no_approved_skiftleder = not any(h.approved_for(sl) for h in holders)
    if trainee_skiftleder and no_approved_skiftleder:
        warnings.append(SkiftlederInTrainingWarning(shift_id))
    if all(h.status is QualificationStatus.IN_TRAINING for h in holders):
        warnings.append(NoApprovedVolunteerOnShiftWarning(shift_id))
    in_training = sorted(
        {h.place_kind for h in holders if h.status is QualificationStatus.IN_TRAINING},
        key=lambda kind: kind.value,
    )
    for kind in in_training:
        if kind is sl and no_approved_skiftleder:
            continue  # already said: there is no approved skiftleder at all
        if not any(kind in h.trains for h in holders):
            warnings.append(NoTrainerOnShiftWarning(shift_id, kind.value))
    return warnings


@dataclass(frozen=True, slots=True)
class PlaceCoverage:
    """A place on a shift and the placements on it."""

    place_id: int
    place_kind: PlaceKind
    holdings: tuple[Holding, ...]


def check_place_count(count: int) -> None:
    """Raises ``InvalidInputError`` when a shift or template would have too few places."""
    if count < MIN_PLACES:
        raise InvalidInputError("places", f"a shift needs at least {MIN_PLACES} places")


def coverage_warnings(
    shift: TimeSpan, places: list[PlaceCoverage], *, published: bool
) -> list[ShiftWarning]:
    """Periods with nobody, one person alone, or no skiftleder on the shift.

    Absent holders do not count as present. A shift nobody is placed on gets no warning while
    its week is a draft (it is not planned yet), and "nobody" for the whole shift once published.
    """
    present = {p.place_id: [h.span for h in p.holdings if not h.absent] for p in places}
    if not published and not any(p.holdings for p in places):
        return []
    warnings: list[ShiftWarning] = []
    everyone = [span for spans in present.values() for span in spans]
    nobody: list[tuple[datetime, datetime]] = []
    for start, end, count in headcount(shift, everyone):
        if count == 0:
            nobody.append((start, end))
            warnings.append(
                ShiftUncoveredWarning(shift.shift_id, start, end, UncoveredReason.NOBODY)
            )
        elif count == 1:
            warnings.append(ShiftUncoveredWarning(shift.shift_id, start, end, UncoveredReason.ALONE))
    if any(p.place_kind is PlaceKind.SKIFTLEDER for p in places):
        skiftledere = [
            span
            for p in places
            if p.place_kind is PlaceKind.SKIFTLEDER
            for span in present[p.place_id]
        ]
        for start, end in gaps(shift, skiftledere):
            for part in _minus(start, end, nobody):
                warnings.append(
                    ShiftUncoveredWarning(shift.shift_id, *part, UncoveredReason.NO_SKIFTLEDER)
                )
    return warnings


def headcount(
    window: TimeSpan, spans: list[TimeSpan]
) -> list[tuple[datetime, datetime, int]]:
    """``window`` cut into periods, each with how many of ``spans`` cover it.

    Walks the timeline once: +1 where someone arrives, -1 where someone leaves.
    """
    changes: dict[datetime, int] = {}
    for span in spans:
        start = max(span.starts_at, window.starts_at)
        end = min(span.ends_at, window.ends_at)
        if start < end:
            changes[start] = changes.get(start, 0) + 1
            changes[end] = changes.get(end, 0) - 1
    moments = sorted({window.starts_at, window.ends_at, *changes})
    periods: list[tuple[datetime, datetime, int]] = []
    count = 0
    for start, end in zip(moments, moments[1:]):
        count += changes.get(start, 0)
        if periods and periods[-1][2] == count:
            periods[-1] = (periods[-1][0], end, count)
        else:
            periods.append((start, end, count))
    return periods


def gaps(window: TimeSpan, spans: list[TimeSpan]) -> list[tuple[datetime, datetime]]:
    """The parts of ``window`` that none of ``spans`` covers."""
    result: list[tuple[datetime, datetime]] = []
    cursor = window.starts_at
    for span in sorted(spans, key=lambda s: s.starts_at):
        if span.starts_at > cursor:
            result.append((cursor, min(span.starts_at, window.ends_at)))
        cursor = max(cursor, span.ends_at)
        if cursor >= window.ends_at:
            break
    if cursor < window.ends_at:
        result.append((cursor, window.ends_at))
    return [(start, end) for start, end in result if start < end]


def _minus(
    start: datetime, end: datetime, holes: list[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    """``start``-``end`` with the ``holes`` taken out, so a period with nobody is not also
    reported as a period without a skiftleder."""
    parts = [(start, end)]
    for hole_start, hole_end in holes:
        parts = [
            piece
            for part_start, part_end in parts
            for piece in ((part_start, min(part_end, hole_start)), (max(part_start, hole_end), part_end))
            if piece[0] < piece[1]
        ]
    return parts


def week_start(day: date) -> date:
    """The Monday of the week ``day`` is in."""
    return day - timedelta(days=day.weekday())


def week_bounds(monday: date) -> tuple[datetime, datetime]:
    """The week from Monday 00:00 to the next Monday 00:00, Oslo time."""
    start = datetime.combine(monday, time(0), tzinfo=OSLO)
    return start, datetime.combine(monday + timedelta(days=7), time(0), tzinfo=OSLO)


def shift_times(day: date, start: time, end: time) -> tuple[datetime, datetime]:
    """Start and end in Oslo time. An end at or before the start is on the next day."""
    starts_at = datetime.combine(day, start, tzinfo=OSLO)
    end_day = day if end > start else day + timedelta(days=1)
    return starts_at, datetime.combine(end_day, end, tzinfo=OSLO)


def generation_dates(
    weekday: int, first: date, last: date, closed: list[tuple[date, date]]
) -> list[date]:
    """The dates from ``first`` to ``last`` on ``weekday`` that are not in a closed period."""
    day = first + timedelta(days=(weekday - first.weekday()) % 7)
    dates: list[date] = []
    while day <= last:
        if not any(start <= day <= end for start, end in closed):
            dates.append(day)
        day += timedelta(days=7)
    return dates
