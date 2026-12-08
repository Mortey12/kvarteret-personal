"""The leader API through the real service on migrated PostgreSQL: a leader reads the board,
places someone with the week version, and is told when someone else changed the week."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.roles import UserRole
from app.db.session import reset_request_session, set_request_session
from app.dependencies import get_current_user, get_shifts_service
from app.main import create_app
from tests.e2e.conftest import requires_e2e_database
from tests.e2e.test_shifts_service import (
    KARI,
    OLA,
    STJERNESALEN,
    WEEK,
    _places,
    _seed,
    _service,
    _setup_stjernesalen,
)

pytestmark = requires_e2e_database

BASE = "/api/v1/shifts"
WRITE = {"X-Skiftlista-Client": "leader-page"}


@pytest_asyncio.fixture
async def places(e2e_engine, clean_database):
    async with e2e_engine.begin() as conn:
        await conn.execute(text("TRUNCATE public.shift_venues, public.courses RESTART IDENTITY CASCADE"))
    # Committed before the test, so the app's own database sessions see it.
    async with AsyncSession(e2e_engine) as session, session.begin():
        token = set_request_session(session)
        try:
            await _seed(session)
            await _setup_stjernesalen(_service())
            found = await _places(_service())
        finally:
            reset_request_session(token)
    return found


@pytest_asyncio.fixture
async def client():
    app = create_app()
    admin = SimpleNamespace(
        auth_user_id=uuid4(), user_account_id=1, username="admin", email="admin@example.dev",
        display_name="Admin", role=UserRole.ADMIN, is_impersonated=False,
    )
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_shifts_service] = _service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http
    await app.state.container.database_runtime_manager.aclose()


async def test_a_leader_reads_the_board_and_places_with_the_week_version(places, client) -> None:
    week_url = f"{BASE}/groups/{STJERNESALEN}/weeks/{WEEK.isoformat()}"
    board = await client.get(week_url)
    assert board.status_code == 200
    version = board.json()["version"]
    assert board.headers["etag"] == f'"{version}"'
    assert [p["place_kind"] for p in board.json()["shifts"][0]["places"]] == [
        "skiftleder", "skjenker", "skjenker",
    ]

    place_url = f"{BASE}/places/{places['skjenker1']}/placements"
    payload = {"volunteer_id": KARI}
    refused = await client.post(place_url, json=payload)
    assert refused.status_code == 403

    placed = await client.post(place_url, json=payload, headers={**WRITE, "If-Match": str(version)})
    assert placed.status_code == 201
    assert placed.headers["etag"] == f'"{version + 1}"'

    # Another leader still holds the old version: refused, with the new one. Ola, from
    # Grøndahls, would be allowed; only the version stops it.
    stale = await client.post(
        f"{BASE}/places/{places['skjenker2']}/placements",
        json={"volunteer_id": OLA},
        headers={**WRITE, "If-Match": str(version)},
    )
    assert stale.status_code == 409
    assert stale.json() == {"code": "week_changed", "data": {"version": version + 1}}

    # With the version from the last answer, the next change needs no new read of the week.
    fresh = await client.post(
        f"{BASE}/places/{places['skjenker2']}/placements",
        json={"volunteer_id": OLA},
        headers={**WRITE, "If-Match": placed.headers["etag"]},
    )
    assert fresh.status_code == 201

    board = (await client.get(week_url)).json()
    assert board["version"] == version + 2
    names = [p["name"] for place in board["shifts"][0]["places"] for p in place["placements"]]
    assert names == ["Kari B", "Ola N"]

    pool = (await client.get(f"{week_url}/pool")).json()
    assert {m["volunteer_id"] for m in pool} >= {KARI, 12}


async def test_me_gives_the_name_and_the_links_of_personals_top_bar(client) -> None:
    answer = await client.get(f"{BASE}/me")
    assert answer.status_code == 200
    body = answer.json()
    assert body["name"] == "Admin"
    assert body["admin"] is True
    assert body["manages"] is True
    assert isinstance(body["pending_applications"], int)


async def test_logout_needs_the_client_header_and_ends_the_session(client) -> None:
    assert (await client.post(f"{BASE}/logout")).status_code == 403
    done = await client.post(f"{BASE}/logout", headers=WRITE)
    assert done.status_code == 204
