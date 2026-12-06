"""The volunteer API through the real service on migrated PostgreSQL: a volunteer in
Stjernesalen sees the free places, is told why they cannot take the skiftleder place, takes a
skjenker place and answers for next week."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import reset_request_session, set_request_session
from app.dependencies import get_shifts_service
from app.domain.shifts.repository import ShiftsRepository
from app.domain.shifts.service import ShiftsService
from app.main import create_app
from tests.e2e.conftest import requires_e2e_database
from tests.e2e.test_shifts_service import (
    ADMIN,
    KARI,
    NOW,
    STJERNESALEN,
    WEEK,
    _places,
    _seed,
    _setup_stjernesalen,
)

pytestmark = requires_e2e_database

BASE = "/api/v1/mobile-card/shifts"


def _service() -> ShiftsService:
    return ShiftsService(ShiftsRepository(), clock=lambda: NOW)


@pytest_asyncio.fixture
async def places(e2e_engine, clean_database):
    async with e2e_engine.begin() as conn:
        await conn.execute(text("TRUNCATE public.shift_venues, public.courses RESTART IDENTITY CASCADE"))
    # Committed before the test, so the app's own database sessions see it.
    async with AsyncSession(e2e_engine) as session, session.begin():
        token = set_request_session(session)
        try:
            await _seed(session)
            service = _service()
            await _setup_stjernesalen(service)
            await service.publish_week(STJERNESALEN, WEEK, ADMIN)
            found = await _places(service)
        finally:
            reset_request_session(token)
    return found


@pytest_asyncio.fixture
async def client():
    # In the test's own event loop, so the app's database connections stay in one loop.
    app = create_app()
    app.dependency_overrides[get_shifts_service] = _service
    token = app.state.container.mobile_card_service.sessions.build_token({"person_id": KARI})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as http:
        yield http
    await app.state.container.database_runtime_manager.aclose()


async def test_a_volunteer_finds_and_takes_a_free_place(places, client) -> None:

    assert (await client.get(f"{BASE}/groups")).json() == [
        {"group_id": STJERNESALEN, "name": "Stjernesalen"}
    ]
    free = (await client.get(f"{BASE}/free-places", params={"first": WEEK.isoformat()})).json()
    assert [(p["place_id"], p["free"], p["allowed"]) for p in free] == [
        (places["skiftleder"], 1, False), (places["skjenker1"], 2, True)
    ]

    check = (await client.get(f"{BASE}/places/{places['skiftleder']}/check")).json()
    assert check["allowed"] is False
    assert check["refusals"][0]["code"] == "not_qualified"

    taken = await client.post(f"{BASE}/places/{places['skjenker1']}/placement")
    assert taken.status_code == 201
    assert taken.json()["placement"]["volunteer_id"] == KARI

    again = await client.post(f"{BASE}/places/{places['skjenker2']}/placement")
    assert again.status_code == 409
    assert again.json()["code"] == "already_on_shift"

    mine = (await client.get(f"{BASE}/placements")).json()
    assert [p["shift_id"] for p in mine] == [places["shift"]]


async def test_a_volunteer_answers_for_a_draft_week(places, client) -> None:

    wishes = (await client.get(f"{BASE}/wishes", params={"month": "2027-01"})).json()
    next_friday = [w for w in wishes if w["starts_at"].startswith("2027-01-22")]
    assert len(next_friday) == 1 and next_friday[0]["answer"] is None

    payload = {"answers": [{"shift_id": next_friday[0]["shift_id"], "answer": "want"}]}
    assert (await client.put(f"{BASE}/wishes", json=payload)).status_code == 204
    wishes = (await client.get(f"{BASE}/wishes", params={"month": "2027-01"})).json()
    assert [w["answer"] for w in wishes if w["shift_id"] == next_friday[0]["shift_id"]] == ["want"]

    # All or nothing: a refused answer leaves the draft-week answer in the same call unsaved.
    mixed = {"answers": [
        {"shift_id": next_friday[0]["shift_id"], "answer": "cannot"},
        {"shift_id": places["shift"], "answer": "can"},
    ]}
    assert (await client.put(f"{BASE}/wishes", json=mixed)).status_code == 409
    wishes = (await client.get(f"{BASE}/wishes", params={"month": "2027-01"})).json()
    assert [w["answer"] for w in wishes if w["shift_id"] == next_friday[0]["shift_id"]] == ["want"]

    published = {"answers": [{"shift_id": places["shift"], "answer": "can"}]}
    refused = await client.put(f"{BASE}/wishes", json=published)
    assert refused.status_code == 409
    assert refused.json()["code"] == "week_published"

    assert (await client.put(
        f"{BASE}/weeks/{date(2027, 1, 20).isoformat()}/note", json={"note": "Bare fredag"}
    )).status_code == 204


async def test_own_placements_wait_for_the_week_to_be_published(places, client, e2e_engine) -> None:
    next_week = WEEK + timedelta(days=7)
    async with AsyncSession(e2e_engine) as session, session.begin():
        token = set_request_session(session)
        try:
            week = await _service().get_week(STJERNESALEN, next_week, ADMIN)
            draft = week.shifts[0]
            await _service().place_volunteer(draft.places[1].place_id, KARI, ADMIN)
        finally:
            reset_request_session(token)

    # A leader's draft is not the volunteer's shift yet.
    mine = (await client.get(f"{BASE}/placements")).json()
    assert draft.shift_id not in [p["shift_id"] for p in mine]

    async with AsyncSession(e2e_engine) as session, session.begin():
        token = set_request_session(session)
        try:
            await _service().publish_week(STJERNESALEN, next_week, ADMIN)
        finally:
            reset_request_session(token)

    mine = (await client.get(f"{BASE}/placements")).json()
    assert draft.shift_id in [p["shift_id"] for p in mine]
