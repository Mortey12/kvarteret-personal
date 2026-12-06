from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time
from typing import get_args

import pytest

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
    NotQualifiedError,
    NotQualifiedWarning,
    OutsidePoolWarning,
    OverlappingShiftError,
    PlaceTakenError,
    PrerequisiteNotMetError,
    PrerequisiteOverriddenWarning,
    ShiftCancelledError,
    Severity,
    ShiftStartedError,
    ShiftUncoveredWarning,
    ShiftWarning,
    SkiftlederInTrainingWarning,
    UncoveredReason,
    WeekNotPublishedError,
    WishedCannotWarning,
    severity,
)
from app.domain.shifts.rules import (
    OSLO,
    Holder,
    Holding,
    MissingCourse,
    PlaceCoverage,
    PlacementFacts,
    TimeSpan,
    age_on,
    check_place_count,
    check_placement,
    course_is_valid,
    coverage_warnings,
    gaps,
    generation_dates,
    headcount,
    partial_span,
    shift_times,
    shift_warnings,
    week_start,
)
from app.domain.shifts.tables import WeekState, WishAnswer

FRIDAY_NIGHT = datetime(2027, 1, 15, 20, 0, tzinfo=OSLO)
SATURDAY_3AM = datetime(2027, 1, 16, 3, 0, tzinfo=OSLO)
SHIFT = TimeSpan(shift_id=100, starts_at=FRIDAY_NIGHT, ends_at=SATURDAY_3AM)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=OSLO)

ALLOWED = PlacementFacts(
    place_id=1,
    place_kind=PlaceKind.SKJENKER,
    volunteer_id=10,
    by_leader=False,
    now=datetime(2027, 1, 10, 12, 0, tzinfo=OSLO),
    span=SHIFT,
    shift_cancelled=False,
    week_state=WeekState.PUBLISHED,
    holdings=(),
    on_shift_already=False,
    in_pool=True,
    qualification=QualificationStatus.APPROVED,
    venue_min_age=None,
    birth_date=None,
)


def _refusals(facts: PlacementFacts, **kwargs) -> list[type]:
    return [type(error) for error in check_placement(facts, **kwargs).refusals]


def test_a_free_place_in_a_published_week_is_allowed() -> None:
    check = check_placement(ALLOWED)
    assert check.refusals == []
    assert check.warnings == []


def test_each_rule_refuses_on_its_own() -> None:
    cases = {
        ShiftCancelledError: replace(ALLOWED, shift_cancelled=True),
        WeekNotPublishedError: replace(ALLOWED, week_state=WeekState.DRAFT),
        ShiftStartedError: replace(ALLOWED, now=FRIDAY_NIGHT),
        PlaceTakenError: replace(ALLOWED, holdings=(Holding(11, SHIFT),)),
        AlreadyOnShiftError: replace(ALLOWED, on_shift_already=True),
        NotInPoolError: replace(ALLOWED, in_pool=False),
        NotQualifiedError: replace(ALLOWED, qualification=None),
    }
    for error, facts in cases.items():
        assert _refusals(facts) == [error]


def test_in_training_counts_as_qualified() -> None:
    assert _refusals(replace(ALLOWED, qualification=QualificationStatus.IN_TRAINING)) == []


def test_a_place_with_an_absent_holder_can_be_taken() -> None:
    assert _refusals(replace(ALLOWED, holdings=(Holding(11, SHIFT, absent=True),))) == []


def test_a_leader_may_place_in_a_draft_week_and_after_the_start() -> None:
    facts = replace(ALLOWED, by_leader=True, week_state=WeekState.DRAFT, now=FRIDAY_NIGHT)
    assert _refusals(facts) == []


def test_age_limit() -> None:
    venue = replace(ALLOWED, venue_min_age=20)
    assert _refusals(replace(venue, birth_date=date(2007, 1, 16))) == [AgeRequirementNotMetError]
    assert _refusals(replace(venue, birth_date=date(2007, 1, 15))) == []


def test_age_is_checked_on_the_day_they_arrive() -> None:
    # Turns 20 on Saturday; a leader has her arrive at 00:30 on Saturday.
    arrives_after_midnight = partial_span(SHIFT, _at(16, 0, 30), None)
    facts = replace(
        ALLOWED,
        by_leader=True,
        span=arrives_after_midnight,
        venue_min_age=20,
        birth_date=date(2007, 1, 16),
    )
    assert _refusals(facts) == []


def test_missing_birth_date_refuses_a_volunteer_and_warns_a_leader() -> None:
    venue = replace(ALLOWED, venue_min_age=20)
    assert _refusals(venue) == [AgeRequirementNotMetError]
    check = check_placement(replace(venue, by_leader=True))
    assert check.refusals == []
    assert check.warnings == [BirthDateMissingWarning(place_id=1, volunteer_id=10)]


def test_a_leader_may_confirm_any_missing_course() -> None:
    brannkurs = MissingCourse(course_id=5)
    barkurs = MissingCourse(course_id=6)
    facts = replace(ALLOWED, by_leader=True, missing_courses=(brannkurs, barkurs))

    check = check_placement(facts, override=True)

    assert check.refusals == []
    assert check.warnings == [
        PrerequisiteOverriddenWarning(1, 10, 5),
        PrerequisiteOverriddenWarning(1, 10, 6),
    ]
    # Without override, or as the volunteer, both courses refuse.
    assert _refusals(facts) == [PrerequisiteNotMetError, PrerequisiteNotMetError]
    volunteer = replace(facts, by_leader=False)
    assert _refusals(volunteer, override=True) == [PrerequisiteNotMetError] * 2


def test_shift_warnings() -> None:
    approved = QualificationStatus.APPROVED
    training = QualificationStatus.IN_TRAINING
    skiftleder, skjenker = PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER
    # An approved skiftleder who takes trainees for both.
    trainer = frozenset({skiftleder, skjenker})

    assert shift_warnings(1, []) == []
    assert shift_warnings(
        1, [Holder(skiftleder, approved, trainer, trainer), Holder(skjenker, training)]
    ) == []
    assert shift_warnings(1, [Holder(skiftleder, training), Holder(skjenker, approved)]) == [
        SkiftlederInTrainingWarning(1)
    ]
    assert shift_warnings(1, [Holder(skjenker, training), Holder(skjenker, training)]) == [
        NoApprovedVolunteerOnShiftWarning(1),
        NoTrainerOnShiftWarning(1, "skjenker"),
    ]


def test_the_skiftleder_who_trains_a_skiftleder_holds_an_ordinary_place() -> None:
    approved = QualificationStatus.APPROVED
    training = QualificationStatus.IN_TRAINING
    skiftleder, skjenker = PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER
    both = frozenset({skiftleder, skjenker})

    trainee = Holder(skiftleder, training)
    # The trainer on a skjenker place is an approved skiftleder who takes trainees: no warning.
    assert shift_warnings(1, [trainee, Holder(skjenker, approved, both, both)]) == []
    # An approved skiftleder who does not take trainees: the shift has no trainer.
    reluctant = Holder(skjenker, approved, both, frozenset({skjenker}))
    assert shift_warnings(1, [trainee, reluctant]) == [NoTrainerOnShiftWarning(1, "skiftleder")]


def test_a_new_member_needs_someone_who_trains_new_members() -> None:
    approved = QualificationStatus.APPROVED
    training = QualificationStatus.IN_TRAINING
    skiftleder, skjenker = PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER
    both = frozenset({skiftleder, skjenker})

    new_member = Holder(skjenker, training)
    # This skiftleder trains skiftledere but not new members.
    only_skiftledere = Holder(skiftleder, approved, both, frozenset({skiftleder}))
    assert shift_warnings(1, [only_skiftledere, new_member]) == [
        NoTrainerOnShiftWarning(1, "skjenker")
    ]
    assert shift_warnings(1, [Holder(skiftleder, approved, both, both), new_member]) == []


def test_age_on() -> None:
    assert age_on(date(2007, 3, 1), date(2027, 2, 28)) == 19
    assert age_on(date(2007, 3, 1), date(2027, 3, 1)) == 20


def test_a_course_is_valid_for_four_semesters() -> None:
    assert course_is_valid(20261, 20261)
    assert course_is_valid(20261, 20272)
    assert not course_is_valid(20261, 20281)
    assert not course_is_valid(20272, 20271)


def test_week_start_is_monday() -> None:
    assert week_start(date(2027, 1, 17)) == date(2027, 1, 11)
    assert week_start(date(2027, 1, 11)) == date(2027, 1, 11)


def test_a_shift_that_ends_after_midnight_ends_the_next_day() -> None:
    starts_at, ends_at = shift_times(date(2027, 1, 15), time(20), time(3))
    assert starts_at == datetime(2027, 1, 15, 20, tzinfo=OSLO)
    assert ends_at == datetime(2027, 1, 16, 3, tzinfo=OSLO)


def test_generation_skips_closed_periods() -> None:
    fridays = generation_dates(
        4,
        date(2027, 1, 1),
        date(2027, 1, 31),
        closed=[(date(2027, 1, 14), date(2027, 1, 16))],
    )
    assert fridays == [date(2027, 1, 1), date(2027, 1, 8), date(2027, 1, 22), date(2027, 1, 29)]


def test_a_shift_elsewhere_at_the_same_time_is_refused_for_leaders_too() -> None:
    other_bar = TimeSpan(shift_id=200, starts_at=_at(15, 22), ends_at=_at(16, 2))
    facts = replace(ALLOWED, by_leader=True, other_spans=(other_bar,))

    check = check_placement(facts)

    assert [type(error) for error in check.refusals] == [OverlappingShiftError]
    assert check.refusals[0].shift_id == 200


def test_a_shift_that_starts_when_the_other_ends_does_not_overlap() -> None:
    next_morning = TimeSpan(shift_id=200, starts_at=SATURDAY_3AM, ends_at=_at(16, 9))
    assert _refusals(replace(ALLOWED, other_spans=(next_morning,))) == []


def test_another_shift_the_same_day_gives_a_warning() -> None:
    day_shift = TimeSpan(shift_id=200, starts_at=_at(15, 11), ends_at=_at(15, 17))

    check = check_placement(replace(ALLOWED, other_spans=(day_shift,)))

    assert check.refusals == []
    assert check.warnings == [
        MultipleShiftsOnDayWarning(10, date(2027, 1, 15)),
        MultipleShiftsInWeekWarning(10, date(2027, 1, 11)),
    ]


def test_leaving_early_frees_the_rest_of_the_evening() -> None:
    leaves_at_23 = partial_span(SHIFT, None, _at(15, 23))
    later_elsewhere = TimeSpan(shift_id=200, starts_at=_at(15, 23, 30), ends_at=_at(16, 3))

    facts = replace(ALLOWED, span=leaves_at_23, other_spans=(later_elsewhere,))

    assert _refusals(facts) == []


def test_partial_times_must_be_inside_the_shift() -> None:
    assert partial_span(SHIFT, None, None) == SHIFT
    assert partial_span(SHIFT, _at(15, 22), None).starts_at == _at(15, 22)
    for arrives_at, leaves_at in [
        (_at(15, 19), None),
        (None, _at(16, 4)),
        (_at(15, 23), _at(15, 22)),
    ]:
        with pytest.raises(InvalidInputError):
            partial_span(SHIFT, arrives_at, leaves_at)


def test_two_people_can_share_a_place_one_after_the_other() -> None:
    ola_until_21 = Holding(11, partial_span(SHIFT, None, _at(15, 21)))
    kari_from_21 = partial_span(SHIFT, _at(15, 21), None)
    kari_from_2030 = partial_span(SHIFT, _at(15, 20, 30), None)

    assert _refusals(replace(ALLOWED, span=kari_from_21, holdings=(ola_until_21,))) == []
    assert _refusals(replace(ALLOWED, span=kari_from_2030, holdings=(ola_until_21,))) == [
        PlaceTakenError
    ]


SKJENKER, SKIFTLEDER = PlaceKind.SKJENKER, PlaceKind.SKIFTLEDER


def _place(place_id: int, kind: PlaceKind, *holdings: Holding) -> PlaceCoverage:
    return PlaceCoverage(place_id, kind, holdings)


def test_an_empty_shift_is_only_warned_once_the_week_is_published() -> None:
    places = [_place(1, SKIFTLEDER), _place(2, SKJENKER)]
    assert coverage_warnings(SHIFT, places, published=False) == []
    assert coverage_warnings(SHIFT, places, published=True) == [
        ShiftUncoveredWarning(100, FRIDAY_NIGHT, SATURDAY_3AM, reason=UncoveredReason.NOBODY)
    ]


def test_a_fully_covered_shift_gets_no_coverage_warning() -> None:
    places = [
        _place(1, SKIFTLEDER, Holding(10, SHIFT)),
        _place(
            2,
            SKJENKER,
            Holding(11, partial_span(SHIFT, None, _at(15, 21))),
            Holding(12, partial_span(SHIFT, _at(15, 21), None)),
        ),
    ]
    assert coverage_warnings(SHIFT, places, published=True) == []


def test_both_arriving_at_21_leaves_nobody_on_the_shift_from_20() -> None:
    from_21 = partial_span(SHIFT, _at(15, 21), None)
    places = [_place(1, SKIFTLEDER, Holding(10, from_21)), _place(2, SKJENKER, Holding(11, from_21))]

    warnings = coverage_warnings(SHIFT, places, published=True)

    assert warnings == [
        ShiftUncoveredWarning(100, FRIDAY_NIGHT, _at(15, 21), reason=UncoveredReason.NOBODY),
    ]


def test_skiftleder_arriving_late_leaves_the_shift_without_a_skiftleder() -> None:
    places = [
        _place(1, SKIFTLEDER, Holding(10, partial_span(SHIFT, _at(15, 21), None))),
        _place(2, SKJENKER, Holding(11, SHIFT)),
    ]

    warnings = coverage_warnings(SHIFT, places, published=True)

    assert warnings == [
        ShiftUncoveredWarning(100, FRIDAY_NIGHT, _at(15, 21), reason=UncoveredReason.ALONE),
        ShiftUncoveredWarning(100, FRIDAY_NIGHT, _at(15, 21), reason=UncoveredReason.NO_SKIFTLEDER),
    ]


def test_absent_holders_do_not_count_as_present() -> None:
    places = [
        _place(1, SKIFTLEDER, Holding(10, SHIFT, absent=True)),
        _place(2, SKJENKER, Holding(11, SHIFT, absent=True)),
    ]

    warnings = coverage_warnings(SHIFT, places, published=True)

    assert ShiftUncoveredWarning(100, FRIDAY_NIGHT, SATURDAY_3AM, reason=UncoveredReason.NOBODY) in warnings


def test_gaps_keep_the_latest_leaving_time() -> None:
    # Kari leaves before Ola; the bar is not empty until Ola leaves at 23.
    ola = TimeSpan(100, FRIDAY_NIGHT, _at(15, 23))
    kari = TimeSpan(100, _at(15, 21), _at(15, 22))
    assert gaps(SHIFT, [ola, kari]) == [(_at(15, 23), SATURDAY_3AM)]


def test_headcount_counts_who_is_there() -> None:
    ola = TimeSpan(100, FRIDAY_NIGHT, _at(15, 23))
    kari = TimeSpan(100, _at(15, 21), _at(15, 22))
    assert headcount(SHIFT, [ola, kari]) == [
        (FRIDAY_NIGHT, _at(15, 21), 1),
        (_at(15, 21), _at(15, 22), 2),
        (_at(15, 22), _at(15, 23), 1),
        (_at(15, 23), SATURDAY_3AM, 0),
    ]


def test_one_person_alone_on_the_shift_is_warned() -> None:
    places = [
        _place(1, SKIFTLEDER, Holding(10, partial_span(SHIFT, None, _at(15, 23)))),
        _place(2, SKJENKER, Holding(11, partial_span(SHIFT, _at(15, 21), _at(15, 22)))),
    ]

    uncovered = [w for w in coverage_warnings(SHIFT, places, published=True) if isinstance(w, ShiftUncoveredWarning)]

    assert [(w.starts_at, w.ends_at, w.reason) for w in uncovered] == [
        (FRIDAY_NIGHT, _at(15, 21), UncoveredReason.ALONE),
        (_at(15, 22), _at(15, 23), UncoveredReason.ALONE),
        (_at(15, 23), SATURDAY_3AM, UncoveredReason.NOBODY),
    ]


def test_a_shift_needs_at_least_two_places() -> None:
    check_place_count(2)
    with pytest.raises(InvalidInputError):
        check_place_count(1)


def test_one_person_placed_is_warned_as_alone_right_away() -> None:
    places = [_place(1, SKIFTLEDER, Holding(10, SHIFT)), _place(2, SKJENKER)]
    assert coverage_warnings(SHIFT, places, published=False) == [
        ShiftUncoveredWarning(100, FRIDAY_NIGHT, SATURDAY_3AM, reason=UncoveredReason.ALONE)
    ]


def test_severity_marks_what_stops_a_shift_as_a_problem() -> None:
    def uncovered(reason: UncoveredReason) -> ShiftUncoveredWarning:
        return ShiftUncoveredWarning(100, FRIDAY_NIGHT, SATURDAY_3AM, reason)

    assert severity(uncovered(UncoveredReason.NOBODY)) is Severity.PROBLEM
    assert severity(uncovered(UncoveredReason.NO_SKIFTLEDER)) is Severity.PROBLEM
    assert severity(NoApprovedVolunteerOnShiftWarning(100)) is Severity.PROBLEM
    assert severity(WishedCannotWarning(1, 10)) is Severity.PROBLEM
    assert severity(uncovered(UncoveredReason.ALONE)) is Severity.WARNING
    assert severity(SkiftlederInTrainingWarning(100)) is Severity.WARNING
    assert severity(MultipleShiftsOnDayWarning(10, date(2027, 1, 15))) is Severity.PROBLEM
    # What a leader confirmed against the rules is red until it is sorted out.
    assert severity(NotQualifiedWarning(1, 10, "skjenker")) is Severity.PROBLEM
    assert severity(OutsidePoolWarning(1, 10)) is Severity.PROBLEM
    assert severity(PrerequisiteOverriddenWarning(1, 10, 5)) is Severity.PROBLEM


def test_every_warning_is_one_of_the_twelve() -> None:
    # A new warning must be added to ShiftWarning, and given a severity, on purpose.
    assert len(get_args(ShiftWarning)) == 12


def test_a_leader_placing_someone_who_said_cannot_is_warned() -> None:
    said_cannot = replace(ALLOWED, wish=WishAnswer.CANNOT)

    leader = check_placement(replace(said_cannot, by_leader=True))

    assert leader.refusals == []
    assert leader.warnings == [WishedCannotWarning(place_id=1, volunteer_id=10)]
    # Taking the place yourself means you changed your mind.
    assert check_placement(said_cannot).warnings == []


def test_a_week_off_counts_as_cannot_for_a_leader() -> None:
    check = check_placement(replace(ALLOWED, by_leader=True, week_off=True, wish=WishAnswer.WANT))
    assert check.warnings == [WishedCannotWarning(place_id=1, volunteer_id=10, week_off=True)]


def test_another_shift_the_same_week_gives_a_week_warning() -> None:
    tuesday = TimeSpan(shift_id=200, starts_at=_at(12, 20), ends_at=_at(13, 2))
    next_monday = TimeSpan(shift_id=300, starts_at=_at(18, 20), ends_at=_at(19, 2))

    assert check_placement(replace(ALLOWED, other_spans=(tuesday,))).warnings == [
        MultipleShiftsInWeekWarning(10, date(2027, 1, 11))
    ]
    assert check_placement(replace(ALLOWED, other_spans=(next_monday,))).warnings == []


def test_a_leader_may_confirm_any_place_without_the_qualification() -> None:
    for kind in (PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER, PlaceKind.KOKK):
        facts = replace(ALLOWED, place_kind=kind, qualification=None, by_leader=True)

        refused = check_placement(facts)
        confirmed = check_placement(facts, override=True)

        assert [type(error) for error in refused.refusals] == [NotQualifiedError]
        assert refused.only_confirmable()
        assert confirmed.refusals == []
        assert confirmed.warnings == [NotQualifiedWarning(1, 10, kind.value)]


def test_a_leader_may_confirm_someone_outside_the_pool() -> None:
    facts = replace(ALLOWED, in_pool=False, by_leader=True)
    assert check_placement(facts).only_confirmable()
    confirmed = check_placement(facts, override=True)
    assert confirmed.refusals == []
    assert confirmed.warnings == [OutsidePoolWarning(place_id=1, volunteer_id=10)]


def test_age_and_time_refusals_stay_for_a_leader_who_confirms() -> None:
    too_young = replace(
        ALLOWED, by_leader=True, venue_min_age=20, birth_date=date(2007, 1, 16), qualification=None
    )
    taken = replace(ALLOWED, by_leader=True, holdings=(Holding(11, SHIFT),))
    on_shift = replace(ALLOWED, by_leader=True, on_shift_already=True)

    young = check_placement(too_young, override=True)
    assert [type(error) for error in young.refusals] == [AgeRequirementNotMetError]
    assert not check_placement(too_young).only_confirmable()
    assert _refusals(taken, override=True) == [PlaceTakenError]
    assert _refusals(on_shift, override=True) == [AlreadyOnShiftError]


def test_a_volunteer_never_confirms() -> None:
    facts = replace(ALLOWED, qualification=None, in_pool=False)
    assert _refusals(facts, override=True) == [NotInPoolError, NotQualifiedError]


def test_someone_on_trial_never_takes_a_place_themselves() -> None:
    from app.domain.shifts.errors import NotPermittedError

    on_trial = replace(ALLOWED, on_trial=True, qualification=QualificationStatus.IN_TRAINING)
    assert NotPermittedError in _refusals(on_trial)
    # A leader places them.
    assert _refusals(replace(on_trial, by_leader=True)) == []
