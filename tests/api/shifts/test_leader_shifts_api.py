"""The leader API: who may use it, the write protection, the week version, and the board as
data. The service is a stand-in; its rules are tested in tests/unit/domain and tests/e2e."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.auth.roles import UserRole
from app.dependencies import get_current_user, get_qualifications_service, get_shifts_service
from app.domain.qualifications import errors as qualification_errors
from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import (
    NoApprovedVolunteerOnShiftWarning,
    WeekChangedError,
)
from app.domain.shifts.models import (
    Actor,
    AnswerStatus,
    GroupRef,
    Placement,
    PlacementResult,
    PlacementView,
    PlaceView,
    PoolMember,
    ShiftView,
    Suggestion,
    TrialInfo,
    Week,
    WeekStatus,
    WishCounts,
)
from app.domain.shifts.tables import WeekState, WishAnswer
from app.main import create_app

BASE = "/api/v1/shifts"
WRITE = {"X-Skiftlista-Client": "leader-page"}
STARTS = datetime(2027, 1, 15, 19, tzinfo=UTC)
ENDS = datetime(2027, 1, 16, 2, tzinfo=UTC)


def _user(role: UserRole):
    return SimpleNamespace(
        auth_user_id=uuid4(), user_account_id=1, username="leader",
        email="leader@example.dev", display_name="Leader", role=role, is_impersonated=False,
    )


@pytest.fixture
def api():
    app = create_app()
    service = SimpleNamespace(
        **{
            name: AsyncMock()
            for name in (
                "list_manageable_groups", "leader_home_groups", "get_week", "get_pool", "suggest_placements",
                "publish_week", "place_volunteer", "remove_placement", "set_week_off",
                "set_week_note",
            )
        }
    )
    qualifications = SimpleNamespace(
        set_qualification=AsyncMock(),
        remove_qualification=AsyncMock(),
        set_takes_trainees=AsyncMock(),
    )
    user = _user(UserRole.GROUP_ADMIN)
    app.dependency_overrides[get_shifts_service] = lambda: service
    app.dependency_overrides[get_qualifications_service] = lambda: qualifications
    app.dependency_overrides[get_current_user] = lambda: user
    return SimpleNamespace(
        app=app, client=TestClient(app), service=service, qualifications=qualifications,
        user=user, actor=Actor(auth_user_id=user.auth_user_id),
    )


def _as(api, user) -> None:
    api.app.dependency_overrides[get_current_user] = lambda: user


def test_only_admin_and_gruppeadmin_may_plan(api):
    api.service.list_manageable_groups.return_value = [GroupRef(2, "Stjernesalen"), GroupRef(3, "Grøndahls")]
    api.service.leader_home_groups.return_value = {2}
    assert api.client.get(f"{BASE}/groups").json() == [
        {"group_id": 2, "name": "Stjernesalen", "own": True},
        {"group_id": 3, "name": "Grøndahls", "own": False},
    ]
    admin = _user(UserRole.ADMIN)
    _as(api, admin)
    api.client.get(f"{BASE}/groups")
    api.service.list_manageable_groups.assert_awaited_with(
        Actor(auth_user_id=admin.auth_user_id, is_admin=True)
    )
    _as(api, _user(UserRole.VOLUNTEER))
    refused = api.client.get(f"{BASE}/groups")
    assert refused.status_code == 403
    assert refused.json()["code"] == "not_permitted"
    _as(api, None)
    assert api.client.get(f"{BASE}/groups").status_code == 401


def test_a_write_without_the_client_header_is_refused(api):
    response = api.client.delete(f"{BASE}/placements/41")
    assert response.status_code == 403
    assert response.json()["code"] == "not_permitted"
    api.service.remove_placement.assert_not_awaited()
    api.service.remove_placement.return_value = 7
    removed = api.client.delete(f"{BASE}/placements/41", headers=WRITE)
    assert removed.status_code == 204
    assert removed.headers["etag"] == '"7"'


def test_the_week_comes_with_its_version_and_the_board_as_data(api):
    api.service.get_week.return_value = Week(
        2, date(2027, 1, 11), WeekState.DRAFT,
        [
            ShiftView(
                21, 2, "Kveldsskift", "Stjernesalen", STARTS, ENDS, False,
                [PlaceView(31, PlaceKind.SKJENKER, 1, [
                    PlacementView(41, 31, 7, "Kari B", None, None, False, None, WishAnswer.WANT)
                ])],
                WishCounts(want=1, unanswered=3),
                [NoApprovedVolunteerOnShiftWarning(21)],
            )
        ],
        version=5,
    )
    response = api.client.get(f"{BASE}/groups/2/weeks/2027-01-13")
    assert response.headers["etag"] == '"5"'
    body = response.json()
    assert body["version"] == 5
    shift = body["shifts"][0]
    assert shift["places"][0]["placements"][0]["name"] == "Kari B"
    assert shift["wish_counts"] == {"want": 1, "can": 0, "cannot": 0, "unanswered": 3}
    assert shift["warnings"] == [
        {"code": "no_approved_volunteer_on_shift", "severity": "problem", "data": {"shift_id": 21}}
    ]
    api.service.get_week.assert_awaited_once_with(2, date(2027, 1, 13), api.actor)


def test_if_match_is_sent_on_and_a_changed_week_is_refused(api):
    api.service.place_volunteer.return_value = PlacementResult(
        Placement(41, 31, 21, 7, None, None, False, week_version=6), []
    )
    payload = {"volunteer_id": 7, "override": True}
    headers = {**WRITE, "If-Match": '"5"'}
    placed = api.client.post(f"{BASE}/places/31/placements", json=payload, headers=headers)
    assert placed.status_code == 201
    # The new version comes back, for the next change.
    assert placed.headers["etag"] == '"6"'
    api.service.place_volunteer.assert_awaited_once_with(
        31, 7, api.actor, override=True, expected_version=5
    )
    api.service.place_volunteer.side_effect = WeekChangedError(6)
    changed = api.client.post(f"{BASE}/places/31/placements", json=payload, headers=headers)
    assert changed.status_code == 409
    assert changed.json() == {"code": "week_changed", "data": {"version": 6}}
    bad = api.client.post(
        f"{BASE}/places/31/placements", json=payload, headers={**WRITE, "If-Match": "abc"}
    )
    assert bad.status_code == 422


def test_the_pool_shows_who_is_on_trial(api):
    api.service.get_pool.return_value = [
        PoolMember(
            9, "Nora P", 2, {}, 0, 0, 0, [], AnswerStatus.STARTED, [], {21: WishAnswer.CAN},
            False, None, trial=TrialInfo(date(2027, 1, 25), has_trial_shift=False),
        )
    ]
    member = api.client.get(f"{BASE}/groups/2/weeks/2027-01-11/pool").json()[0]
    assert member["trial"] == {"ends_on": "2027-01-25", "has_trial_shift": False}
    assert member["wishes"] == {"21": "can"}


def test_suggestions_carry_their_reason_as_data(api):
    api.service.suggest_placements.return_value = [Suggestion(31, 21, 7, WishAnswer.WANT, 2)]
    assert api.client.get(f"{BASE}/groups/2/weeks/2027-01-11/suggestions").json() == [
        {"place_id": 31, "shift_id": 21, "volunteer_id": 7, "answer": "want",
         "shifts_so_far": 2, "role": None}
    ]


def test_publish_passes_the_version(api):
    api.service.publish_week.return_value = WeekStatus(
        date(2027, 1, 11), WeekState.PUBLISHED, False, version=6
    )
    response = api.client.post(
        f"{BASE}/groups/2/weeks/2027-01-11/publish", headers={**WRITE, "If-Match": "5"}
    )
    assert response.json()["state"] == "published"
    assert response.headers["etag"] == '"6"'
    api.service.publish_week.assert_awaited_once_with(
        2, date(2027, 1, 11), api.actor, expected_version=5
    )


def test_a_volunteers_week_changes_only_what_is_sent(api):
    url = f"{BASE}/volunteers/7/weeks/2027-01-11"
    assert api.client.put(url, json={"off": True}, headers=WRITE).status_code == 204
    api.service.set_week_off.assert_awaited_once_with(7, date(2027, 1, 11), True, api.actor)
    api.service.set_week_note.assert_not_awaited()
    api.client.put(url, json={"note": None}, headers=WRITE)
    api.service.set_week_note.assert_awaited_once_with(7, date(2027, 1, 11), None, api.actor)


def test_training_goes_through_the_qualifications_service(api):
    api.qualifications.set_qualification.return_value = SimpleNamespace(
        volunteer_id=7, group_id=2, place_kind=PlaceKind.SKJENKER,
        status=QualificationStatus.IN_TRAINING, takes_trainees=True,
    )
    url = f"{BASE}/groups/2/volunteers/7/qualifications/skjenker"
    response = api.client.put(url, json={"status": "in_training"}, headers=WRITE)
    assert response.json()["status"] == "in_training"
    api.qualifications.set_qualification.side_effect = qualification_errors.NotPermittedError(2)
    refused = api.client.put(url, json={"status": "approved"}, headers=WRITE)
    assert refused.status_code == 403
    assert refused.json()["code"] == "not_permitted"
    api.qualifications.remove_qualification.side_effect = (
        qualification_errors.QualificationNotFoundError(7, 2, "skjenker")
    )
    assert api.client.delete(url, headers=WRITE).status_code == 404


def test_a_leader_turns_training_shifts_off_for_someone(api):
    api.qualifications.set_takes_trainees.return_value = SimpleNamespace(
        volunteer_id=7, group_id=2, place_kind=PlaceKind.SKIFTLEDER,
        status=QualificationStatus.APPROVED, takes_trainees=False,
    )
    url = f"{BASE}/groups/2/volunteers/7/qualifications/skiftleder/takes-trainees"
    response = api.client.put(url, json={"takes_trainees": False}, headers=WRITE)
    assert response.json()["takes_trainees"] is False
    call = api.qualifications.set_takes_trainees.await_args.kwargs
    assert call["takes_trainees"] is False
    assert call["actor"].auth_user_id == api.user.auth_user_id
