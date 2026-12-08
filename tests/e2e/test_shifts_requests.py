"""Asking for shifts once a week is published, on migrated PostgreSQL, with the small Skjenke from
test_shifts_service: a volunteer takes a free place in their own bar when they may, and otherwise
asks for the shift (a "want" the leader sees), also in other bars of their pool, but only where
they have a qualification for a place on the shift."""

from __future__ import annotations

from datetime import date, time

import pytest
from sqlalchemy import text

from app.db.session import current_session
from app.domain.qualifications.tables import PlaceKind
from app.domain.shifts.errors import (
    InvalidInputError,
    NotFoundError,
    NotPermittedError,
    PrerequisiteNotMetError,
    WeekPublishedError,
)
from app.domain.shifts.models import AnswerStatus, GroupSettings, Template
from app.domain.shifts.tables import WishAnswer
from tests.e2e.conftest import requires_e2e_database
from tests.e2e.test_shifts_service import (
    ADMIN,
    FRIDAY,
    KARI,
    OLA,
    SARA,
    SKJENKE,
    STJERNESALEN,
    WEEK,
    _places,
    _service,
    _setup_stjernesalen,
)
from tests.e2e.test_shifts_service import session  # noqa: F401  (the fixture every test uses)
from tests.e2e.test_shifts_trial import NORA, _start_trial, _volunteer

pytestmark = [requires_e2e_database, pytest.mark.usefixtures("session")]

KJOKKENET = 4


async def _setup_kitchen(service) -> int:
    """Kjøkkenet, a kitchen under Skjenke with the same pool, and one Friday shift of kokker."""
    db = current_session()
    assert db is not None
    await db.execute(text("""
        INSERT INTO public.groups (id, slug, name, is_active, active_through_semester, parent_group_id)
        VALUES (4, 'kjokkenet', 'Kjøkkenet', true, 20271, 1)
    """))
    await service.save_group_settings(GroupSettings(KJOKKENET, True, SKJENKE), ADMIN)
    await service.save_template(
        Template(
            template_id=None,
            group_id=KJOKKENET,
            venue_id=1,
            title="Kjøkken",
            weekday=4,
            start_time=time(17),
            end_time=time(22),
            active=True,
            places=[PlaceKind.KOKK, PlaceKind.KOKK],
        ),
        ADMIN,
    )
    await service.generate_shifts(KJOKKENET, WEEK, date(2027, 1, 24), ADMIN)
    await service.publish_week(KJOKKENET, WEEK, ADMIN)
    week = await service.get_week(KJOKKENET, WEEK, ADMIN)
    return week.shifts[0].shift_id


async def test_own_bar_take_or_ask_and_other_bars_ask() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    kari = {p.place_kind: p for p in await service.list_free_places(KARI, WEEK, FRIDAY, _volunteer(KARI))}
    # Kari is an approved skjenker in Stjernesalen: she takes a skjenker place, and asks for the
    # skiftleder place, which a leader may give her.
    assert kari[PlaceKind.SKJENKER].action == "take"
    assert kari[PlaceKind.SKIFTLEDER].action == "request"

    # Sara has no brannkurs: she asks, and the leader decides.
    sara = {p.place_kind: p for p in await service.list_free_places(SARA, WEEK, FRIDAY, _volunteer(SARA))}
    assert sara[PlaceKind.SKJENKER].action == "request"
    assert [type(r) for r in sara[PlaceKind.SKJENKER].refusals] == [PrerequisiteNotMetError]

    # Ola is from Grøndahls: in Stjernesalen he can only ask.
    ola = {p.place_kind: p for p in await service.list_free_places(OLA, WEEK, FRIDAY, _volunteer(OLA))}
    assert ola[PlaceKind.SKJENKER].action == "request"
    assert ola[PlaceKind.SKJENKER].requested is False
    await service.set_wishes(OLA, [(places["shift"], WishAnswer.WANT)], _volunteer(OLA))
    ola = {p.place_kind: p for p in await service.list_free_places(OLA, WEEK, FRIDAY, _volunteer(OLA))}
    assert ola[PlaceKind.SKJENKER].requested is True
    with pytest.raises(NotPermittedError):
        await service.place_volunteer(places["skjenker1"], OLA, _volunteer(OLA))
    # In a published week the answer is asking (want) or taking it back (cannot), not "can".
    with pytest.raises(WeekPublishedError):
        await service.set_wishes(OLA, [(places["shift"], WishAnswer.CAN)], _volunteer(OLA))

    # The leader sees Ola's request in the pool.
    pool = {m.volunteer_id: m for m in await service.get_pool(STJERNESALEN, WEEK, ADMIN)}
    assert pool[OLA].wishes[places["shift"]] is WishAnswer.WANT


async def test_a_wish_from_the_planning_is_not_a_request() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    # Kari wants the shift while the week is planned, and is not placed on it.
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.WANT)], _volunteer(KARI))
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    # Her wish is not a request waiting for an answer: she can take the place herself.
    kari = {p.place_kind: p for p in await service.list_free_places(KARI, WEEK, FRIDAY, _volunteer(KARI))}
    assert (kari[PlaceKind.SKJENKER].action, kari[PlaceKind.SKJENKER].requested) == ("take", False)
    assert (await service.get_week(STJERNESALEN, WEEK, ADMIN)).shifts[0].requested_by == []

    # Asking after publishing is a request, in the app and on the leader page alike.
    await service.set_wishes(KARI, [(places["shift"], WishAnswer.WANT)], _volunteer(KARI))
    kari = {p.place_kind: p for p in await service.list_free_places(KARI, WEEK, FRIDAY, _volunteer(KARI))}
    assert kari[PlaceKind.SKIFTLEDER].requested is True
    assert (await service.get_week(STJERNESALEN, WEEK, ADMIN)).shifts[0].requested_by == [KARI]


async def test_nobody_asks_for_another_bar_in_a_draft_week() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    with pytest.raises(NotFoundError):
        await service.set_wishes(OLA, [(places["shift"], WishAnswer.WANT)], _volunteer(OLA))


async def _board_member(volunteer_id: int) -> None:
    """Moves the volunteer's verv to Skjenkegruppen itself: on the board, with no bar of their own."""
    db = current_session()
    assert db is not None
    await db.execute(text("""
        INSERT INTO public.assignment_roles (id, name, group_id, penguin_points)
        VALUES (3, 'Nestleder', 1, 2)
    """))
    await db.execute(
        text("UPDATE public.role_assignments SET group_id = 1, role_id = 3 WHERE volunteer_id = :v"),
        {"v": volunteer_id},
    )


async def test_a_board_member_answers_wishes_in_every_bar_of_the_pool() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await _board_member(OLA)

    # A verv in Skjenkegruppen itself, the bar's pool group: Ola answers the draft week like
    # Stjernesalen's own members, and the leader sees it.
    assert places["shift"] in {w.shift_id for w in await service.list_wishes(OLA, WEEK, _volunteer(OLA))}
    await service.set_wishes(OLA, [(places["shift"], WishAnswer.CAN)], _volunteer(OLA))
    pool = {m.volunteer_id: m for m in await service.get_pool(STJERNESALEN, WEEK, ADMIN)}
    assert pool[OLA].wishes[places["shift"]] is WishAnswer.CAN

    # The app lists the bar for him, so Skiftlista is not empty.
    assert [g.group_id for g in await service.get_volunteer_access(OLA, _volunteer(OLA))] == [
        STJERNESALEN
    ]

    # Once published, he takes a free place there as the bar's own members do.
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)
    free = await service.list_free_places(OLA, WEEK, FRIDAY, _volunteer(OLA))
    assert free
    assert "take" in {p.action for p in free}
    place = next(p for p in free if p.action == "take")
    await service.place_volunteer(place.place_id, OLA, _volunteer(OLA))
    week = await service.get_week(STJERNESALEN, WEEK, ADMIN)
    assert OLA in {
        p.volunteer_id for s in week.shifts for pl in s.places for p in pl.placements
    }


async def test_a_board_member_gets_no_wishes_where_they_are_not_qualified() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    places = await _places(service)
    await _board_member(OLA)
    db = current_session()
    assert db is not None
    await db.execute(text("DELETE FROM public.volunteer_qualifications WHERE volunteer_id = 11"))

    assert await service.list_wishes(OLA, WEEK, _volunteer(OLA)) == []
    with pytest.raises(NotPermittedError):
        await service.set_wishes(OLA, [(places["shift"], WishAnswer.WANT)], _volunteer(OLA))


async def test_the_kitchen_is_only_for_kokker() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    kitchen_shift = await _setup_kitchen(service)

    free = await service.list_free_places(KARI, WEEK, FRIDAY, _volunteer(KARI))
    assert kitchen_shift not in {p.shift_id for p in free}
    with pytest.raises(NotPermittedError):
        await service.set_wishes(KARI, [(kitchen_shift, WishAnswer.WANT)], _volunteer(KARI))

    # A leader gives Kari kokk without any verv: now she may ask for the kitchen shift.
    db = current_session()
    assert db is not None
    await db.execute(text("""
        INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)
        VALUES (10, 4, 'kokk', 'approved')
    """))
    free = await service.list_free_places(KARI, WEEK, FRIDAY, _volunteer(KARI))
    assert {p.action for p in free if p.shift_id == kitchen_shift} == {"request"}
    await service.set_wishes(KARI, [(kitchen_shift, WishAnswer.WANT)], _volunteer(KARI))


async def test_someone_on_trial_asks_only_in_their_own_bar() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    kitchen_shift = await _setup_kitchen(service)
    await _start_trial()
    places = await _places(service)
    await service.publish_week(STJERNESALEN, WEEK, ADMIN)

    free = await service.list_free_places(NORA, WEEK, FRIDAY, _volunteer(NORA))
    assert {p.shift_id for p in free} == {places["shift"]}
    assert {p.action for p in free if p.place_kind is PlaceKind.SKJENKER} == {"request"}
    with pytest.raises(NotFoundError):
        await service.set_wishes(NORA, [(kitchen_shift, WishAnswer.WANT)], _volunteer(NORA))
    # A leader may still place her in another bar, after confirming.
    kitchen = await service.get_week(KJOKKENET, WEEK, ADMIN)
    result = await service.place_volunteer(
        kitchen.shifts[0].places[0].place_id, NORA, ADMIN, override=True
    )
    assert result.placement.volunteer_id == NORA


async def test_a_board_member_is_expected_to_answer_only_where_they_work() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    await _board_member(OLA)

    # Not one of Stjernesalen's own: no answer is not "not answered".
    pool = {m.volunteer_id: m for m in await service.get_pool(STJERNESALEN, WEEK, ADMIN)}
    assert pool[OLA].answer_status is AnswerStatus.NOT_EXPECTED
    assert pool[OLA].work_bars == []

    chosen = await service.set_work_bars(OLA, [STJERNESALEN], _volunteer(OLA))
    assert ([g.group_id for g in chosen.choices], chosen.chosen) == ([STJERNESALEN], [STJERNESALEN])
    pool = {m.volunteer_id: m for m in await service.get_pool(STJERNESALEN, WEEK, ADMIN)}
    assert pool[OLA].answer_status is AnswerStatus.NOT_ANSWERED
    assert pool[OLA].work_bars == [STJERNESALEN]
    # The bar's own members are not board members.
    assert pool[KARI].work_bars is None


async def test_work_bars_are_only_bars_under_the_board() -> None:
    service = _service()
    await _setup_stjernesalen(service)
    with pytest.raises(InvalidInputError):
        # Kari has her verv in Stjernesalen itself, not on the board.
        await service.set_work_bars(KARI, [STJERNESALEN], _volunteer(KARI))
