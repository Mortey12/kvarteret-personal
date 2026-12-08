"""ShiftsService on migrated PostgreSQL, with a small Skjenke: Skjenkegruppen above Stjernesalen
and Grøndahls. Friday shifts 20:00-03:00 with one skiftleder and two skjenker places."""

from __future__ import annotations

from datetime import date, datetime, time
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import reset_request_session, set_request_session
from app.domain.qualifications.tables import PlaceKind
from app.domain.shifts.errors import (
    ConfirmationRequiredError,
    NotQualifiedWarning,
    PrerequisiteOverriddenWarning,
    InvalidInputError,
    NotPermittedError,
    OverlappingShiftError,
    PlaceTakenError,
    PrerequisiteNotMetError,
    ShiftUncoveredWarning,
    UncoveredReason,
    WeekChangedError,
    WeekNotPublishedError,
    WishedCannotWarning,
)
from app.domain.shifts.models import Actor, GroupSettings, Template
from app.domain.shifts.repository import ShiftsRepository
from app.domain.shifts.rules import OSLO
from app.domain.shifts.service import ShiftsService
from app.domain.shifts.tables import WeekState, WishAnswer
from tests.e2e.conftest import requires_e2e_database

pytestmark = requires_e2e_database

SKJENKE, STJERNESALEN, GRONDAHLS = 1, 2, 3
KARI, OLA, EVEN, SARA = 10, 11, 12, 13
BRANNKURS = 1
WEEK = date(2027, 1, 11)
FRIDAY = date(2027, 1, 15)
NOW = datetime(2027, 1, 4, 12, 0, tzinfo=OSLO)
ADMIN = Actor(auth_user_id=uuid4(), is_admin=True)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=OSLO)


@pytest_asyncio.fixture
async def session(e2e_engine, clean_database):
    async with e2e_engine.begin() as conn:
        await conn.execute(text("TRUNCATE public.shift_venues, public.courses RESTART IDENTITY CASCADE"))
    async with AsyncSession(e2e_engine) as session, session.begin():
        await _seed(session)
        token = set_request_session(session)
        try:
            yield session
        finally:
            reset_request_session(token)


async def _seed(session) -> None:
    await session.execute(text("""
        INSERT INTO public.groups (id, slug, name, is_active, active_through_semester, parent_group_id)
        VALUES (1, 'skjenke', 'Skjenkegruppen', true, 20271, NULL),
               (2, 'stjernesalen', 'Stjernesalen', true, 20271, 1),
               (3, 'grondahls', 'Grøndahls', true, 20271, 1)
    """))
    await session.execute(text("""
        INSERT INTO public.volunteer_records (id, first_name, last_name, gender, birth_date, created_at)
        VALUES (10, 'Kari', 'B', 'U', '2000-01-01', now()), (11, 'Ola', 'N', 'U', '2000-01-01', now()),
               (12, 'Even', 'M', 'U', '2000-01-01', now()), (13, 'Sara', 'H', 'U', '2000-01-01', now())
    """))
    await session.execute(text("""
        INSERT INTO public.assignment_roles (id, name, group_id, penguin_points)
        VALUES (1, 'Barista', 2, 1), (2, 'Pubdyr', 3, 1)
    """))
    await session.execute(text("""
        INSERT INTO public.role_assignments (volunteer_id, group_id, role_id, semester, contract_signed)
        VALUES (10, 2, 1, 20271, true), (11, 3, 2, 20271, true), (12, 2, 1, 20271, true),
               (13, 2, 1, 20271, true)
    """))
    # Skjenker on Skjenkegruppen counts in every bar; Even is skiftleder in Stjernesalen.
    await session.execute(text("""
        INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)
        VALUES (10, 1, 'skjenker', 'approved'), (11, 1, 'skjenker', 'approved'),
               (12, 2, 'skiftleder', 'approved'), (13, 1, 'skjenker', 'in_training')
    """))
    await session.execute(text("""
        INSERT INTO public.courses (id, name) VALUES (1, 'Brannkurs')
    """))
    await session.execute(text(
        "INSERT INTO public.group_course_requirements (course_id, group_id) VALUES (1, 1)"
    ))
    await session.execute(text("""
        INSERT INTO public.course_completions (volunteer_id, course_id, completed_semester)
        VALUES (10, 1, 20262), (11, 1, 20262), (12, 1, 20262)
    """))
    await session.execute(text(
        "INSERT INTO public.shift_venues (id, name, min_age) VALUES (1, 'Stjernesalen', NULL)"
    ))


async def _setup_stjernesalen(service: ShiftsService) -> None:
    await service.save_group_settings(GroupSettings(STJERNESALEN, True, SKJENKE), ADMIN)
    await service.save_template(
        Template(
            template_id=None,
            group_id=STJERNESALEN,
            venue_id=1,
            title="Kveld",
            weekday=4,
            start_time=time(20),
            end_time=time(3),
            active=True,
            places=[PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER, PlaceKind.SKJENKER],
        ),
        ADMIN,
    )
    await service.generate_shifts(STJERNESALEN, WEEK, date(2027, 1, 24), ADMIN)


async def _places(service: ShiftsService) -> dict[str, int]:
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    places = week.shifts[0].places
    return {"skiftleder": places[0].place_id, "skjenker1": places[1].place_id,
            "skjenker2": places[2].place_id, "shift": week.shifts[0].shift_id}


def _service() -> ShiftsService:
    return ShiftsService(ShiftsRepository(), clock=lambda: NOW)


async def test_generating_twice_creates_each_shift_once(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)

    again = await service.generate_shifts(STJERNESALEN, WEEK, date(2027, 1, 24), ADMIN)

    assert again.created == []
    assert len(again.skipped) == 2
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert [s.starts_at for s in week.shifts] == [at(15, 20)]
    assert week.shifts[0].ends_at == at(16, 3)
    assert [p.place_kind for p in week.shifts[0].places] == [
        PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER, PlaceKind.SKJENKER
    ]


async def test_a_leader_places_and_the_board_shows_warnings(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)

    result = await service.place_volunteer(places["skiftleder"], EVEN, ADMIN)

    assert ShiftUncoveredWarning(
        places["shift"], at(15, 20), at(16, 3), UncoveredReason.ALONE
    ) in result.warnings
    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert week.state is WeekState.DRAFT
    assert week.shifts[0].warnings == []
    assert [p.placements[0].name for p in week.shifts[0].places[:2]] == ["Even M", "Kari B"]


async def test_someone_from_another_bar_in_the_pool_can_be_placed(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)

    await service.place_volunteer(places["skjenker1"], OLA, ADMIN)

    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    assert [m.name for m in pool][-1] == "Ola N"  # other bars last
    assert next(m for m in pool if m.volunteer_id == OLA).shifts_this_week == 1


async def test_missing_course_refuses_unless_a_leader_overrides(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)

    with pytest.raises(ConfirmationRequiredError) as asked:
        await service.place_volunteer(places["skjenker1"], SARA, ADMIN)
    assert [type(r) for r in asked.value.reasons] == [PrerequisiteNotMetError]
    result = await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)

    assert result.placement.volunteer_id == SARA
    assert PrerequisiteOverriddenWarning(places["skjenker1"], SARA, BRANNKURS) in result.warnings


async def test_volunteers_take_places_only_in_published_weeks_and_their_wish_becomes_want(
    session,
) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    kari = Actor(auth_user_id=uuid4(), volunteer_id=KARI)
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.CANNOT)], kari)

    with pytest.raises(WeekNotPublishedError):
        await service.place_volunteer(places["skjenker1"], KARI, kari)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    free = await service.list_free_places(KARI, WEEK, FRIDAY, kari)
    # One row per place kind: the skiftleder place and the two skjenker places.
    assert sorted((row.place_kind.value, row.free) for row in free) == [
        ("skiftleder", 1), ("skjenker", 2)
    ]
    await service.place_volunteer(places["skjenker1"], KARI, kari)

    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    assert next(m for m in pool if m.volunteer_id == KARI).wishes == {
        places["shift"]: WishAnswer.WANT
    }
    with pytest.raises(NotPermittedError):
        await service.place_volunteer(places["skjenker2"], OLA, kari)


async def test_a_volunteer_cannot_check_a_place_outside_their_own_bar(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    ola = Actor(auth_user_id=uuid4(), volunteer_id=OLA)

    with pytest.raises(NotPermittedError):
        await service.check_placement(places["skjenker1"], OLA, ola)
    result = await service.check_placement(places["skjenker1"], OLA, ADMIN)

    assert result.refusals == []


async def test_a_want_set_after_publishing_is_a_request_on_the_board(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    kari = Actor(auth_user_id=uuid4(), volunteer_id=KARI)
    # Kari wanted the shift before the week was published: an ordinary answer.
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.WANT)], kari)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert week.shifts[0].requested_by == []

    # Sara asks for it after publishing, as the app does.
    await ShiftsRepository().set_wish(SARA, places["shift"], WishAnswer.WANT.value)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert week.shifts[0].requested_by == [SARA]

    # Once she is placed, she is no longer asking.
    await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert week.shifts[0].requested_by == []


async def test_moving_someone_placed_without_a_course_asks_the_leader_again(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    placed = await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)

    with pytest.raises(ConfirmationRequiredError):
        await service.move_placement(placed.placement.placement_id, places["skjenker2"], ADMIN)
    moved = await service.move_placement(
        placed.placement.placement_id, places["skjenker2"], ADMIN, override=True
    )

    assert moved.placement.place_id == places["skjenker2"]
    assert PrerequisiteOverriddenWarning(places["skjenker2"], SARA, BRANNKURS) in moved.warnings


async def test_a_leader_placing_someone_who_has_the_week_off_gets_a_red_warning(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.set_week_off(KARI, WEEK, True, ADMIN)

    result = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)

    assert WishedCannotWarning(places["skjenker1"], KARI, week_off=True) in result.warnings


async def test_two_people_share_a_place_and_overlap_is_refused(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    ola = await service.place_volunteer(places["skjenker1"], OLA, ADMIN)
    await service.set_placement_times(ola.placement.placement_id, None, at(15, 21), ADMIN)

    with pytest.raises(PlaceTakenError):
        await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    kari = await service.place_volunteer(places["skjenker2"], KARI, ADMIN)
    with pytest.raises(PlaceTakenError):
        await service.move_placement(kari.placement.placement_id, places["skjenker1"], ADMIN)


async def test_only_a_leader_sets_partial_times(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    placed = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    kari = Actor(auth_user_id=uuid4(), volunteer_id=KARI)

    with pytest.raises(NotPermittedError):
        await service.set_placement_times(placed.placement.placement_id, at(15, 21), None, kari)
    with pytest.raises(InvalidInputError):
        await service.set_placement_times(placed.placement.placement_id, at(15, 19), None, ADMIN)


async def test_both_arriving_at_21_gives_nobody_on_the_shift(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    even = await service.place_volunteer(places["skiftleder"], EVEN, ADMIN)
    kari = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    await service.set_placement_times(even.placement.placement_id, at(15, 21), None, ADMIN)

    result = await service.set_placement_times(kari.placement.placement_id, at(15, 21), None, ADMIN)

    assert ShiftUncoveredWarning(
        places["shift"], at(15, 20), at(15, 21), UncoveredReason.NOBODY
    ) in result.warnings


async def test_a_shift_elsewhere_at_the_same_time_is_refused(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await service.save_group_settings(GroupSettings(GRONDAHLS, True, SKJENKE), ADMIN)
    await service.save_template(
        Template(None, GRONDAHLS, 1, "Kveld", 4, time(22), time(2), True,
                 [PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER]),
        ADMIN,
    )
    await service.generate_shifts(GRONDAHLS, WEEK, FRIDAY, ADMIN)
    places = await _places(service)
    await service.place_volunteer(places["skjenker1"], OLA, ADMIN)
    grondahls = await service.get_week(GRONDAHLS, WEEK, ADMIN)

    with pytest.raises(OverlappingShiftError):
        await service.place_volunteer(grondahls.shifts[0].places[1].place_id, OLA, ADMIN)


async def test_reported_absence_still_blocks_a_shift_one_picks_at_the_same_time(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await service.save_template(
        Template(None, STJERNESALEN, 1, "Sen kveld", 4, time(22), time(2), True,
                 [PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER]),
        ADMIN,
    )
    await service.generate_shifts(STJERNESALEN, WEEK, FRIDAY, ADMIN)
    places = await _places(service)
    kari = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    await service.report_absence(kari.placement.placement_id, Actor(None, volunteer_id=KARI))
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    late = next(s for s in week.shifts if s.title == "Sen kveld").places[1].place_id

    # Kari still answers for her absent shift until someone takes it.
    mine = await service.check_placement(late, KARI, Actor(None, volunteer_id=KARI))
    assert OverlappingShiftError in [type(r) for r in mine.refusals]
    # A leader may still place her there.
    theirs = await service.check_placement(late, KARI, ADMIN)
    assert OverlappingShiftError not in [type(r) for r in theirs.refusals]


async def test_an_absent_holder_is_replaced_when_someone_takes_the_place(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    kari = await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    await service.report_absence(
        kari.placement.placement_id, Actor(uuid4(), volunteer_id=KARI), "Syk"
    )

    await service.place_volunteer(places["skjenker1"], OLA, ADMIN)

    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert [p.name for p in week.shifts[0].places[1].placements] == ["Ola N"]


async def test_a_gruppeadmin_of_skjenke_leads_the_bars_but_not_the_other_way(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    skjenke_leader = Actor(auth_user_id=uuid4())
    bar_leader = Actor(auth_user_id=uuid4())
    await session.execute(
        text("""
            INSERT INTO public.group_admin_memberships (auth_user_id, group_id, created_at)
            VALUES (:skjenke, 1, now()), (:bar, 3, now())
        """),
        {"skjenke": skjenke_leader.auth_user_id, "bar": bar_leader.auth_user_id},
    )

    assert [g.name for g in await service.list_manageable_groups(skjenke_leader)] == [
        "Stjernesalen"
    ]
    with pytest.raises(NotPermittedError):
        await service.get_week(STJERNESALEN, WEEK, bar_leader)


async def test_a_shift_keeps_at_least_two_places(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)

    await service.remove_place(places["skjenker2"], ADMIN)

    with pytest.raises(InvalidInputError):
        await service.remove_place(places["skjenker1"], ADMIN)


async def test_copy_week_copies_who_works_where(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.place_volunteer(places["skiftleder"], EVEN, ADMIN)
    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)

    copied = await service.copy_week(STJERNESALEN, WEEK, date(2027, 1, 18), ADMIN)

    names = [p.placements[0].name for p in copied.shifts[0].places if p.placements]
    assert names == ["Even M", "Kari B"]


async def test_only_a_leader_of_the_volunteers_own_bar_agrees_a_week_off(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    skjenke_leader = Actor(auth_user_id=uuid4())
    grondahls_leader = Actor(auth_user_id=uuid4())
    await session.execute(
        text("""
            INSERT INTO public.group_admin_memberships (auth_user_id, group_id, created_at)
            VALUES (:skjenke, 1, now()), (:grondahls, 3, now())
        """),
        {"skjenke": skjenke_leader.auth_user_id, "grondahls": grondahls_leader.auth_user_id},
    )

    # Kari is in Stjernesalen: a Grøndahls leader may place her, but not give her the week off.
    with pytest.raises(NotPermittedError):
        await service.set_week_off(KARI, WEEK, True, grondahls_leader)
    await service.set_week_off(KARI, WEEK, True, skjenke_leader)

    pool = await service.get_pool(STJERNESALEN, WEEK, ADMIN)
    assert next(m for m in pool if m.volunteer_id == KARI).week_off is True


async def test_a_leader_of_another_group_is_refused_before_learning_if_a_group_exists(
    session,
) -> None:
    service = _service()
    stranger = Actor(auth_user_id=uuid4())

    with pytest.raises(NotPermittedError):
        await service.get_week(999, WEEK, stranger)


async def test_the_board_shows_someone_who_lost_their_qualification_in_red(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)
    await session.execute(text(
        "DELETE FROM public.volunteer_qualifications WHERE volunteer_id = 10"
    ))

    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)

    kari = week.shifts[0].places[1].placements[0]
    # She stays placed, with the same red warning as if a leader had confirmed it.
    assert kari.warnings == [NotQualifiedWarning(places["skjenker1"], KARI, "skjenker")]


async def test_the_board_counts_answers_and_who_has_not_answered(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.WANT)], Actor(uuid4(), volunteer_id=KARI))
    await service.set_week_off(EVEN, WEEK, True, ADMIN)

    counts = (await service.get_week(STJERNESALEN, WEEK, ADMIN)).shifts[0].wish_counts

    # Pool: Kari, Even, Sara (Stjernesalen) and Ola (Grøndahls).
    assert (counts.want, counts.can, counts.cannot, counts.unanswered) == (1, 0, 1, 2)


async def test_the_pool_shows_hours_busy_days_answers_and_training(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    sara = await service.place_volunteer(places["skjenker1"], SARA, ADMIN, override=True)
    await service.set_placement_times(sara.placement.placement_id, None, at(15, 23), ADMIN)
    await service.set_wishes(SARA, [(places["shift"], WishAnswer.WANT)], Actor(uuid4(), volunteer_id=SARA))
    # Sara has been in training since before the shift; the shift is over a week later.
    await session.execute(text(
        "UPDATE public.volunteer_qualifications SET created_at = '2027-01-01' WHERE volunteer_id = 13"
    ))
    later = ShiftsService(ShiftsRepository(), clock=lambda: at(20, 12))

    pool = await later.get_pool(STJERNESALEN, WEEK, ADMIN)

    member = next(m for m in pool if m.volunteer_id == SARA)
    assert member.minutes_this_week == 180
    assert member.busy_days == [FRIDAY]
    assert member.answer_status.value == "done"
    assert [(t.place_kind, t.done, t.required, t.ready) for t in member.training] == [
        (PlaceKind.SKJENKER, 1, 3, False)
    ]


async def test_two_leaders_cannot_overwrite_each_other_unknowingly(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    read = await service.get_week(STJERNESALEN, WEEK, ADMIN)

    await service.place_volunteer(
        places["skiftleder"], EVEN, ADMIN, expected_version=read.version
    )

    # The other leader still has the old copy of the week.
    with pytest.raises(WeekChangedError):
        await service.place_volunteer(
            places["skjenker1"], KARI, ADMIN, expected_version=read.version
        )


async def test_changing_a_published_week_is_marked_until_it_is_published_again(session) -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    await service.place_volunteer(places["skjenker1"], KARI, ADMIN)

    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert week.changed_after_publish_by == ADMIN.auth_user_id
    strip = await service.list_week_states(STJERNESALEN, WEEK, date(2027, 1, 18), ADMIN)
    assert [(s.state, s.changed_after_publish) for s in strip] == [
        (WeekState.PUBLISHED, True),
        (WeekState.DRAFT, False),
    ]
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    assert (await service.get_week(STJERNESALEN, WEEK, ADMIN)).changed_after_publish_at is None


async def test_a_shift_copies_the_english_title_of_its_template(session) -> None:
    service = _service()
    await service.save_group_settings(GroupSettings(STJERNESALEN, True, SKJENKE), ADMIN)
    saved = await service.save_template(
        Template(None, STJERNESALEN, 1, "Kveld", 4, time(20), time(3), True,
                 [PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER], title_en="  Evening  "),
        ADMIN,
    )
    assert saved.title_en == "Evening"
    await service.generate_shifts(STJERNESALEN, WEEK, date(2027, 1, 24), ADMIN)
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert [(s.title, s.title_en) for s in week.shifts] == [("Kveld", "Evening")]


async def test_an_empty_english_title_is_none(session) -> None:
    service = _service()
    await service.save_group_settings(GroupSettings(STJERNESALEN, True, SKJENKE), ADMIN)
    saved = await service.save_template(
        Template(None, STJERNESALEN, 1, "Kveld", 4, time(20), time(3), True,
                 [PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER], title_en="  "),
        ADMIN,
    )
    assert saved.title_en is None
