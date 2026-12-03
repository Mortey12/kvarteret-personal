from __future__ import annotations

from datetime import date

from app.domain.shifts.suggest import (
    EnginePlace,
    EngineVolunteer,
    Preference,
    solve_placements,
)

FRIDAY = date(2027, 1, 15)
SATURDAY = date(2027, 1, 16)
WANT, CAN = Preference.WANT, Preference.CAN


def test_nothing_to_place_gives_no_suggestions() -> None:
    assert solve_placements([], [], set(), {}) == []
    place = EnginePlace(1, shift_id=100, day=FRIDAY)
    assert solve_placements([place], [EngineVolunteer(10)], set(), {}) == []


def test_only_allowed_pairs_with_an_answer_are_suggested() -> None:
    place = EnginePlace(1, shift_id=100, day=FRIDAY)
    volunteers = [EngineVolunteer(10), EngineVolunteer(11), EngineVolunteer(12)]
    # 10 is not allowed by the rules; 11 did not answer (or answered cannot).
    allowed = {(1, 11), (1, 12)}
    wishes = {(100, 10): WANT, (100, 12): CAN}

    assert solve_placements([place], volunteers, allowed, wishes) == [(1, 12)]


def test_want_comes_before_can() -> None:
    place = EnginePlace(1, shift_id=100, day=FRIDAY)
    volunteers = [EngineVolunteer(10), EngineVolunteer(11)]
    allowed = {(1, 10), (1, 11)}

    assert solve_placements([place], volunteers, allowed, {(100, 10): CAN, (100, 11): WANT}) == [
        (1, 11)
    ]


def test_fewer_shifts_so_far_comes_first() -> None:
    place = EnginePlace(1, shift_id=100, day=FRIDAY)
    volunteers = [EngineVolunteer(10, shifts_so_far=4), EngineVolunteer(11, shifts_so_far=1)]
    allowed = {(1, 10), (1, 11)}
    wishes = {(100, 10): WANT, (100, 11): WANT}

    assert solve_placements([place], volunteers, allowed, wishes) == [(1, 11)]


def test_a_volunteer_gets_at_most_one_place_a_day_and_their_capacity() -> None:
    friday_a = EnginePlace(1, shift_id=100, day=FRIDAY)
    friday_b = EnginePlace(2, shift_id=101, day=FRIDAY)
    saturday = EnginePlace(3, shift_id=102, day=SATURDAY)
    allowed = {(1, 10), (2, 10), (3, 10)}
    wishes = {(100, 10): WANT, (101, 10): WANT, (102, 10): WANT}
    places = [friday_a, friday_b, saturday]

    once = solve_placements(places, [EngineVolunteer(10, capacity=1)], allowed, wishes)
    twice = solve_placements(places, [EngineVolunteer(10, capacity=3)], allowed, wishes)

    assert len(once) == 1
    assert len(twice) == 2
    assert {place for place, _ in twice} & {1, 2} != {1, 2}


def test_as_many_places_as_possible_are_filled() -> None:
    # Kari wants place 1 most, but only she can take place 2; Ola can only take place 1.
    one = EnginePlace(1, shift_id=100, day=FRIDAY)
    two = EnginePlace(2, shift_id=101, day=SATURDAY)
    allowed = {(1, 10), (2, 10), (1, 11)}
    wishes = {(100, 10): WANT, (101, 10): CAN, (100, 11): CAN}

    assert solve_placements([one, two], [EngineVolunteer(10), EngineVolunteer(11)], allowed, wishes) == [
        (1, 11),
        (2, 10),
    ]


def test_a_higher_priority_place_is_filled_first_when_not_all_can_be() -> None:
    skjenker = EnginePlace(1, shift_id=100, day=FRIDAY, priority=0)
    skiftleder = EnginePlace(2, shift_id=101, day=SATURDAY, priority=1)
    allowed = {(1, 10), (2, 10)}
    wishes = {(100, 10): WANT, (101, 10): CAN}

    assert solve_placements([skjenker, skiftleder], [EngineVolunteer(10)], allowed, wishes) == [
        (2, 10)
    ]


def test_the_same_input_gives_the_same_suggestions() -> None:
    places = [EnginePlace(i, shift_id=100 + i, day=FRIDAY) for i in range(1, 4)]
    volunteers = [EngineVolunteer(v) for v in (10, 11, 12)]
    allowed = {(p.place_id, v.volunteer_id) for p in places for v in volunteers}
    wishes = {(p.shift_id, v.volunteer_id): WANT for p in places for v in volunteers}

    first = solve_placements(places, volunteers, allowed, wishes)

    assert len(first) == 3
    assert all(solve_placements(places, volunteers, allowed, wishes) == first for _ in range(5))



def test_credit_gets_you_the_shift_you_want_first() -> None:
    friday_night = EnginePlace(1, shift_id=100, day=FRIDAY)
    volunteers = [EngineVolunteer(10), EngineVolunteer(11, credit=3)]
    allowed = {(1, 10), (1, 11)}
    wishes = {(100, 10): WANT, (100, 11): WANT}

    assert solve_placements([friday_night], volunteers, allowed, wishes) == [(1, 11)]


def test_credit_never_gets_you_a_shift_you_cannot_or_only_can_do() -> None:
    place = EnginePlace(1, shift_id=100, day=FRIDAY)
    allowed = {(1, 10), (1, 11)}
    keen = EngineVolunteer(10)
    with_credit = EngineVolunteer(11, credit=5)

    # 11 answered cannot: the caller leaves the answer out, and credit cannot add it.
    assert solve_placements([place], [keen, with_credit], allowed, {(100, 10): CAN}) == [(1, 10)]
    # Credit only helps a "want"; "want" without credit still beats "can" with credit.
    wishes = {(100, 10): WANT, (100, 11): CAN}
    assert solve_placements([place], [keen, with_credit], allowed, wishes) == [(1, 10)]
