"""Trial shifts, suggestions and free places on migrated PostgreSQL, with the small Skjenke from
test_shifts_service. Nora is on trial in Stjernesalen: starting her trial gave her a volunteer
profile and a verv there, as Personal does."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.db.session import current_session
from app.domain.qualifications.tables import PlaceKind
from app.domain.shifts.errors import (
    ConfirmationRequiredError,
    NotPermittedError,
    NotQualifiedError,
    NoTrainerOnShiftWarning,
    OverlappingShiftError,
    PrerequisiteOverriddenWarning,
    WeekPublishedError,
)
from app.domain.shifts.models import Actor, OwnTraining, TrainingPartner, TrainingRole
from app.domain.shifts.tables import WishAnswer
from tests.e2e.conftest import requires_e2e_database
from tests.e2e.test_shifts_service import (
    ADMIN,
    EVEN,
    KARI,
    OLA,
    SARA,
    STJERNESALEN,
    WEEK,
    _places,
    _service,
    _setup_stjernesalen,
)
from tests.e2e.test_shifts_service import session  # noqa: F401  (the fixture every test uses)

pytestmark = [requires_e2e_database, pytest.mark.usefixtures("session")]

NORA = 14


async def _start_trial() -> None:
    db = current_session()
    assert db is not None
    await db.execute(text("""
        INSERT INTO public.volunteer_records (id, first_name, last_name, gender, birth_date, created_at)
        VALUES (14, 'Nora', 'P', 'U', '2001-01-01', now())
    """))
    await db.execute(text("""
        INSERT INTO public.role_assignments (id, volunteer_id, group_id, role_id, semester, contract_signed)
        VALUES (900, 14, 2, 1, 20271, false)
    """))
    await db.execute(text("""
        INSERT INTO public.volunteer_application_invites
            (token, email, source, status, trial_shift_attended, trial_started_at, trial_ends_at,
             promoted_volunteer_id, trial_assignment_id, created_at)
        VALUES ('trial-token', 'nora@example.dev', 'test', 'trial', false,
                '2027-01-03 12:00+01', '2027-01-25 12:00+01', 14, 900, now())
    """))


def _volunteer(volunteer_id: int) -> Actor:
    return Actor(auth_user_id=None, volunteer_id=volunteer_id)


async def test_someone_on_trial_answers_and_a_leader_gives_them_a_trial_shift() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await _start_trial()
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    places = await _places(service)

    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    assert pool[0].volunteer_id == NORA
    assert pool[0].trial is not None and pool[0].trial.has_trial_shift is False
    assert pool[0].trial.ends_on == date(2027, 1, 25)

    # She answers for the published week; a volunteer who is not on trial cannot.
    await service.set_wishes(NORA, [(places["shift"], WishAnswer.WANT)], _volunteer(NORA))
    wishes = await service.list_wishes(NORA, WEEK, _volunteer(NORA))
    assert [w.answer for w in wishes if w.shift_id == places["shift"]] == [WishAnswer.WANT]
    with pytest.raises(WeekPublishedError):
        await service.set_wishes(KARI, [(places["shift"], WishAnswer.CAN)], _volunteer(KARI))

    # She never takes a place herself.
    with pytest.raises(NotPermittedError):
        await service.place_volunteer(places["skjenker1"], NORA, _volunteer(NORA))

    # A leader places her as in training; she has no brannkurs, which a leader confirms. On
    # the skiftleder place her trial does not count, so the leader is asked to confirm that too.
    with pytest.raises(ConfirmationRequiredError) as asked:
        await service.place_volunteer(places["skiftleder"], NORA, ADMIN)
    assert NotQualifiedError in {type(r) for r in asked.value.reasons}
    result = await service.place_volunteer(places["skjenker1"], NORA, ADMIN, override=True)
    assert any(isinstance(w, PrerequisiteOverriddenWarning) for w in result.warnings)

    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    nora = next(m for m in pool if m.volunteer_id == NORA)
    assert nora.trial is not None and nora.trial.has_trial_shift is True


async def test_someone_who_reported_absence_is_not_suggested_for_their_own_place() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    shift = places["shift"]
    await service.set_wishes(KARI, [(shift, WishAnswer.WANT)], _volunteer(KARI))
    await service.set_wishes(EVEN, [(shift, WishAnswer.CAN)], _volunteer(EVEN))
    placed = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    await service.report_absence(placed.placement.placement_id, ADMIN, "syk")

    suggestions = await service.suggest_placements(STJERNESALEN, WEEK, ADMIN)

    # Her place is free again, and she wanted the shift, but she said she cannot come.
    assert KARI not in {s.volunteer_id for s in suggestions}
    assert EVEN in {s.volunteer_id for s in suggestions}


async def test_suggestions_fill_free_places_from_answers_and_leave_trial_people_out() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await _start_trial()
    places = await _places(service)
    shift = places["shift"]
    await service.set_wishes(EVEN, [(shift, WishAnswer.CAN)], _volunteer(EVEN))
    await service.set_wishes(KARI, [(shift, WishAnswer.WANT)], _volunteer(KARI))
    # Nora wants it too, but a leader picks her trial shift. Ola and Sara did not answer.
    await service.set_wishes(NORA, [(shift, WishAnswer.WANT)], _volunteer(NORA))

    suggestions = await service.suggest_placements(STJERNESALEN, WEEK, ADMIN)

    pairs = {(s.place_id, s.volunteer_id) for s in suggestions}
    assert (places["skiftleder"], EVEN) in pairs
    assert {v for _, v in pairs} == {EVEN, KARI}
    kari = next(s for s in suggestions if s.volunteer_id == KARI)
    assert kari.answer is WishAnswer.WANT and kari.shifts_so_far == 0
    # Nothing was placed.
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert all(not place.placements for place in week.shifts[0].places)


async def test_free_places_come_as_one_row_per_kind_with_whether_one_may_take_it() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    rows = await service.list_free_places(KARI, WEEK, date(2027, 1, 17), _volunteer(KARI))

    by_kind = {row.place_kind: row for row in rows}
    assert by_kind[PlaceKind.SKJENKER].free == 2
    assert by_kind[PlaceKind.SKJENKER].refusals == []
    assert by_kind[PlaceKind.SKIFTLEDER].free == 1
    assert [type(r) for r in by_kind[PlaceKind.SKIFTLEDER].refusals] == [NotQualifiedError]


async def test_shifts_so_far_count_planned_shifts_before_the_week() -> None:
    # Today is 4 January; planning the week of 18 January counts Kari's shift on 15 January,
    # although it has not happened yet.
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    next_week = date(2027, 1, 18)
    week = await service.get_week(STJERNESALEN, next_week, ADMIN)
    shift = week.shifts[0].shift_id
    await service.set_wishes(KARI, [(shift, WishAnswer.WANT)], _volunteer(KARI))

    suggestions = await service.suggest_placements(STJERNESALEN, next_week, ADMIN)

    kari = next(s for s in suggestions if s.volunteer_id == KARI)
    assert kari.shifts_so_far == 1


async def _kari_is_skiftleder_in_training() -> None:
    db = current_session()
    assert db is not None
    await db.execute(text("""
        INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)
        VALUES (10, 2, 'skiftleder', 'in_training')
    """))


async def _qualify(sql: str) -> None:
    db = current_session()
    assert db is not None
    await db.execute(text(sql))


async def test_a_skiftleder_in_training_is_suggested_with_a_trainer_on_an_ordinary_place() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await _kari_is_skiftleder_in_training()
    # Even trains skiftledere: an approved skiftleder, who is also a skjenker.
    await _qualify(
        "INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)"
        " VALUES (12, 1, 'skjenker', 'approved')"
    )
    places = await _places(service)
    for volunteer in (KARI, EVEN):
        await service.set_wishes(volunteer, [(places["shift"], WishAnswer.CAN)], _volunteer(volunteer))

    suggestions = await service.suggest_placements(STJERNESALEN, WEEK, ADMIN)

    by_volunteer = {s.volunteer_id: s for s in suggestions}
    assert by_volunteer[KARI].place_id == places["skiftleder"]
    assert by_volunteer[KARI].role == "trainee"
    assert by_volunteer[EVEN].place_id in {places["skjenker1"], places["skjenker2"]}
    assert by_volunteer[EVEN].role == "trainer"


async def test_no_training_shift_without_someone_who_takes_trainees() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await _kari_is_skiftleder_in_training()
    await _qualify(
        "INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)"
        " VALUES (12, 1, 'skjenker', 'approved')"
    )
    # Even does not take skiftleder trainees.
    await _qualify(
        "UPDATE public.volunteer_qualifications SET takes_trainees = false"
        " WHERE volunteer_id = 12 AND place_kind = 'skiftleder'"
    )
    places = await _places(service)
    for volunteer in (KARI, EVEN):
        await service.set_wishes(volunteer, [(places["shift"], WishAnswer.CAN)], _volunteer(volunteer))

    suggestions = await service.suggest_placements(STJERNESALEN, WEEK, ADMIN)

    # Kari may still get an ordinary skjenker place, but never the skiftleder place.
    assert (places["skiftleder"], KARI) not in {(s.place_id, s.volunteer_id) for s in suggestions}
    assert all(s.role is None for s in suggestions)

    # Placed by hand anyway, the board says nobody on the shift takes skiftleder trainees.
    await service.place_volunteer(places["skiftleder"], KARI, ADMIN)
    await service.place_volunteer(places["skjenker1"], EVEN, ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert NoTrainerOnShiftWarning(places["shift"], "skiftleder") in week.shifts[0].warnings


async def test_only_an_approved_skiftleder_trains_new_skjenkere() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)

    # Sara is a new skjenker in training; Kari is an approved skjenker but not a skiftleder.
    await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)
    await service.place_volunteer(places["skjenker2"], KARI, ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert NoTrainerOnShiftWarning(places["shift"], "skjenker") in week.shifts[0].warnings

    # Even is an approved skiftleder and skjenker, and trains new members.
    await _qualify(
        "INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)"
        " VALUES (12, 1, 'skjenker', 'approved')"
    )
    await service.place_volunteer(places["skiftleder"], EVEN, ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert NoTrainerOnShiftWarning(places["shift"], "skjenker") not in week.shifts[0].warnings
    pool = {m.volunteer_id: m for m in await service.get_pool(STJERNESALEN, WEEK, ADMIN)}
    assert PlaceKind.SKJENKER not in pool[KARI].trains
    assert PlaceKind.SKJENKER in pool[EVEN].trains


async def test_own_shifts_say_who_trains_whom() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    # Even is an approved skiftleder and skjenker; Sara is a new skjenker; Kari an approved one.
    await _qualify(
        "INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)"
        " VALUES (12, 1, 'skjenker', 'approved')"
    )
    await service.place_volunteer(places["skiftleder"], EVEN, ADMIN)
    await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)
    await service.place_volunteer(places["skjenker2"], KARI, ADMIN)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    async def training(volunteer: int) -> OwnTraining | None:
        return (await service.list_placements(volunteer, _volunteer(volunteer)))[0].training

    assert await training(EVEN) == OwnTraining(
        TrainingRole.TRAINER, (TrainingPartner("Sara H", PlaceKind.SKJENKER),)
    )
    assert await training(SARA) == OwnTraining(
        TrainingRole.TRAINEE, (TrainingPartner("Even M", PlaceKind.SKIFTLEDER),)
    )
    assert await training(KARI) is None

    # Even stops taking new skjenkere: Sara is still on a training shift, with nobody named.
    await _qualify(
        "UPDATE public.volunteer_qualifications SET takes_trainees = false"
        " WHERE volunteer_id = 12 AND place_kind = 'skjenker'"
    )
    assert await training(EVEN) is None
    assert await training(SARA) == OwnTraining(TrainingRole.TRAINEE, ())


async def test_an_overlap_with_a_shift_in_a_draft_week_says_so() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    # Kari's shift is in a draft week: she does not see it in her own list, so a refusal for
    # overlapping it says the week is unpublished.
    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    assert await service.list_placements(KARI, _volunteer(KARI)) == []
    draft = OverlappingShiftError(places["shift"])
    await service._mark_unpublished([draft])
    assert draft.unpublished is True

    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    published = OverlappingShiftError(places["shift"])
    await service._mark_unpublished([published])
    assert published.unpublished is False


async def test_suggestions_never_come_from_other_bars() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    # Ola is in Grøndahls and in Stjernesalen's pool. He answers for his own bar only, so his
    # usual answer for Fridays is what counts here: he wants it.
    await service.set_weekday_wish(OLA, 4, WishAnswer.WANT, _volunteer(OLA))
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.WANT)], _volunteer(KARI))

    suggestions = await service.suggest_placements(STJERNESALEN, WEEK, ADMIN)

    suggested = {s.volunteer_id for s in suggestions}
    assert KARI in suggested
    assert OLA not in suggested


async def test_the_pool_says_who_misses_a_required_course() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    by_id = {m.volunteer_id: m for m in pool}
    # Sara has no brannkurs; Kari has a valid one.
    assert [c.name for c in by_id[13].missing_courses] == ["Brannkurs"]
    assert by_id[KARI].missing_courses == []


async def test_a_leaders_own_bar_comes_from_the_verv_of_their_account() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    db = current_session()
    assert db is not None
    leader = Actor(auth_user_id=uuid4())
    # Even (skiftleder in Stjernesalen) has a leader account.
    await db.execute(text(
        "INSERT INTO public.user_accounts (volunteer_id, auth_user_id, username, email, role,"
        " onboarding_status, created_at, updated_at)"
        " VALUES (12, :auth, 'even', 'even@example.dev', 'Gruppeadmin', 'active', now(), now())"
    ), {"auth": leader.auth_user_id})

    assert await service.leader_home_groups(leader) == {STJERNESALEN}
    assert await service.leader_home_groups(Actor(auth_user_id=uuid4())) == set()
