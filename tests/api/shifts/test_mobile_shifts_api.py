"""The volunteer API: session, translation to the service, and errors as codes.

The service is a stand-in here; its rules are tested in tests/unit/domain and tests/e2e.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.dependencies import get_qualifications_service, get_shifts_service
from app.domain.qualifications.tables import PlaceKind
from app.domain.shifts.errors import (
    MultipleShiftsInWeekWarning,
    NotFoundError,
    NotQualifiedError,
    PlaceTakenError,
    ShiftUncoveredWarning,
    UncoveredReason,
    WeekPublishedError,
)
from app.domain.shifts.models import (
    Actor,
    CheckResult,
    FreePlace,
    GroupRef,
    OwnPlacement,
    OwnTraining,
    Placement,
    PlacementResult,
    TrainingPartner,
    TrainingRole,
    WishItem,
)
from app.domain.shifts.tables import WishAnswer
from app.main import create_app

BASE = "/api/v1/mobile-card/shifts"
VOLUNTEER = 7
ME = Actor(auth_user_id=None, volunteer_id=VOLUNTEER)
STARTS = datetime(2027, 1, 15, 17, tzinfo=UTC)
ENDS = datetime(2027, 1, 15, 23, tzinfo=UTC)


@pytest.fixture
def api():
    app = create_app()
    service = SimpleNamespace(
        **{
            name: AsyncMock()
            for name in (
                "get_volunteer_access",
                "list_free_places",
                "list_placements",
                "check_placement",
                "place_volunteer",
                "report_absence",
                "withdraw_absence",
                "list_wishes",
                "set_wishes",
                "set_weekday_wish",
                "set_week_note",
            )
        }
    )
    app.dependency_overrides[get_shifts_service] = lambda: service
    qualifications = SimpleNamespace(
        list_own_qualifications=AsyncMock(), set_takes_trainees=AsyncMock()
    )
    app.dependency_overrides[get_qualifications_service] = lambda: qualifications
    sessions = app.state.container.mobile_card_service.sessions
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {sessions.build_token({'person_id': VOLUNTEER})}"
    return SimpleNamespace(
        client=client,
        service=service,
        sessions=sessions,
        mobile_card=app.state.container.mobile_card_service,
        qualifications=qualifications,
    )


def _placement() -> Placement:
    return Placement(41, 31, 21, VOLUNTEER, None, None, False)


def test_a_missing_or_bad_session_is_unauthorized(api):
    assert api.client.get(f"{BASE}/groups", headers={"Authorization": ""}).status_code == 401
    bad = api.client.get(f"{BASE}/groups", headers={"Authorization": "Bearer nonsense"})
    assert bad.status_code == 401
    api.service.get_volunteer_access.assert_not_awaited()


def _as(api, payload) -> dict[str, str]:
    return {"Authorization": f"Bearer {api.sessions.build_token(payload)}"}


def _trials(api, monkeypatch, *, active_volunteer=None, approved_volunteer=None):
    trials = SimpleNamespace(
        get_active_trial_applicant=AsyncMock(
            return_value=None
            if active_volunteer is None
            else SimpleNamespace(volunteer_id=active_volunteer)
        ),
        get_approved_volunteer_id=AsyncMock(return_value=approved_volunteer),
    )
    monkeypatch.setattr(api.mobile_card, "trial_applicant_provider", trials)
    return trials


def test_a_session_without_a_volunteer_sees_no_groups_and_may_do_nothing(api, monkeypatch):
    _trials(api, monkeypatch)
    for payload in ({"person_id": 0, "review": True}, {"trial_application_id": 3}):
        headers = _as(api, payload)
        assert api.client.get(f"{BASE}/groups", headers=headers).json() == []
        refused = api.client.get(f"{BASE}/placements", headers=headers)
        assert refused.status_code == 403
        assert refused.json() == {"code": "not_permitted", "data": {}}
    api.service.get_volunteer_access.assert_not_awaited()


def test_someone_on_trial_acts_as_the_volunteer_their_trial_created(api, monkeypatch):
    trials = _trials(api, monkeypatch, active_volunteer=9)
    api.service.list_placements.return_value = []
    api.client.get(f"{BASE}/placements", headers=_as(api, {"trial_application_id": 3}))
    trials.get_active_trial_applicant.assert_awaited_once_with(3)
    api.service.list_placements.assert_awaited_once_with(9, Actor(None, volunteer_id=9))


def test_a_trial_session_from_before_approval_finds_the_volunteer(api, monkeypatch):
    _trials(api, monkeypatch, approved_volunteer=9)
    api.service.get_volunteer_access.return_value = []
    api.client.get(f"{BASE}/groups", headers=_as(api, {"trial_application_id": 3}))
    api.service.get_volunteer_access.assert_awaited_once_with(9, Actor(None, volunteer_id=9))


def test_groups_are_the_volunteers_own(api):
    api.service.get_volunteer_access.return_value = [GroupRef(2, "Stjernesalen")]
    response = api.client.get(f"{BASE}/groups")
    assert response.json() == [{"group_id": 2, "name": "Stjernesalen"}]
    api.service.get_volunteer_access.assert_awaited_once_with(VOLUNTEER, ME)


def test_free_places_default_to_two_weeks_and_refuse_long_ranges(api):
    api.service.list_free_places.return_value = [
        FreePlace(31, PlaceKind.SKJENKER, 21, 2, "Kveldsskift", "Stjernesalen", STARTS, ENDS,
                  free=3, action="take"),
        FreePlace(30, PlaceKind.SKIFTLEDER, 21, 2, "Kveldsskift", "Stjernesalen", STARTS, ENDS,
                  refusals=[NotQualifiedError("skiftleder")], action="request", requested=True),
    ]
    response = api.client.get(f"{BASE}/free-places", params={"first": "2027-01-11"})
    skjenker, skiftleder = response.json()
    assert (skjenker["place_kind"], skjenker["free"], skjenker["allowed"]) == ("skjenker", 3, True)
    assert skiftleder["allowed"] is False
    assert skiftleder["refusals"][0]["code"] == "not_qualified"
    assert (skjenker["action"], skjenker["requested"]) == ("take", False)
    assert (skiftleder["action"], skiftleder["requested"]) == ("request", True)
    api.service.list_free_places.assert_awaited_once_with(
        VOLUNTEER, date(2027, 1, 11), date(2027, 1, 24), ME
    )
    too_long = api.client.get(
        f"{BASE}/free-places", params={"first": "2027-01-01", "last": "2027-03-31"}
    )
    assert too_long.status_code == 422
    assert too_long.json()["code"] == "invalid_input"
    assert too_long.json()["data"]["field"] == "last"


def test_own_placements_show_partial_times_and_absence(api):
    api.service.list_placements.return_value = [
        OwnPlacement(41, PlaceKind.SKJENKER, 21, 2, "Kveldsskift", "Stjernesalen",
                     STARTS, ENDS, None, datetime(2027, 1, 15, 20, tzinfo=UTC), True)
    ]
    body = api.client.get(f"{BASE}/placements").json()[0]
    assert body["leaves_at"].startswith("2027-01-15T20:00")
    assert body["absent"] is True
    assert body["training"] is None


def test_own_placements_say_whom_one_trains(api):
    api.service.list_placements.return_value = [
        OwnPlacement(41, PlaceKind.SKIFTLEDER, 21, 2, "Kveldsskift", "Stjernesalen",
                     STARTS, ENDS, None, None, False,
                     OwnTraining(TrainingRole.TRAINER,
                                 (TrainingPartner("Sara H", PlaceKind.SKJENKER),)))
    ]
    body = api.client.get(f"{BASE}/placements").json()[0]
    assert body["training"] == {
        "role": "trainer",
        "people": [{"name": "Sara H", "place_kind": "skjenker"}],
    }


def test_check_returns_refusals_and_warnings_as_codes(api):
    api.service.check_placement.return_value = CheckResult(
        [NotQualifiedError("skjenker")],
        [MultipleShiftsInWeekWarning(VOLUNTEER, date(2027, 1, 11))],
    )
    response = api.client.get(f"{BASE}/places/31/check")
    assert response.json() == {
        "allowed": False,
        "refusals": [
            {"code": "not_qualified",
             "data": {"place_kind": "skjenker"}}
        ],
        "warnings": [
            {"code": "multiple_shifts_in_week", "severity": "warning",
             "data": {"volunteer_id": VOLUNTEER, "week_start": "2027-01-11"}}
        ],
    }
    api.service.check_placement.assert_awaited_once_with(31, VOLUNTEER, ME)


def test_taking_a_place_returns_the_placement_and_warnings(api):
    api.service.place_volunteer.return_value = PlacementResult(
        _placement(), [ShiftUncoveredWarning(21, STARTS, ENDS, UncoveredReason.ALONE)]
    )
    response = api.client.post(f"{BASE}/places/31/placement")
    assert response.status_code == 201
    body = response.json()
    assert body["placement"]["placement_id"] == 41
    assert body["warnings"][0]["code"] == "shift_uncovered"
    assert body["warnings"][0]["data"]["reason"] == "alone"
    api.service.place_volunteer.assert_awaited_once_with(31, VOLUNTEER, ME)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (PlaceTakenError(), 409, "place_taken"),
        (NotFoundError("Place", 31), 404, "not_found"),
    ],
)
def test_refusals_become_codes_with_status(api, error, status, code):
    api.service.place_volunteer.side_effect = error
    response = api.client.post(f"{BASE}/places/31/placement")
    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.headers["cache-control"] == "private, no-store"


def test_absence_is_reported_with_an_optional_message(api):
    api.service.report_absence.return_value = _placement()
    assert api.client.post(f"{BASE}/placements/41/absence", json={"message": "Syk"}).status_code == 200
    api.service.report_absence.assert_awaited_once_with(41, ME, "Syk")
    api.client.post(f"{BASE}/placements/41/absence")
    api.service.report_absence.assert_awaited_with(41, ME, None)
    api.service.withdraw_absence.return_value = _placement()
    assert api.client.delete(f"{BASE}/placements/41/absence").status_code == 200


def test_wishes_for_a_month(api):
    api.service.list_wishes.return_value = [
        WishItem(21, 2, "Kveldsskift", STARTS, ENDS, WishAnswer.CAN)
    ]
    response = api.client.get(f"{BASE}/wishes", params={"month": "2027-02"})
    assert response.json()[0]["answer"] == "can"
    api.service.list_wishes.assert_awaited_once_with(VOLUNTEER, date(2027, 2, 1), ME)
    assert api.client.get(f"{BASE}/wishes", params={"month": "2027-13"}).status_code == 422


def test_setting_wishes_is_all_or_nothing(api):
    payload = {"answers": [{"shift_id": 21, "answer": "want"}, {"shift_id": 22, "answer": "cannot"}]}
    assert api.client.put(f"{BASE}/wishes", json=payload).status_code == 204
    api.service.set_wishes.assert_awaited_once_with(
        VOLUNTEER, [(21, WishAnswer.WANT), (22, WishAnswer.CANNOT)], ME
    )
    api.service.set_wishes.side_effect = WeekPublishedError()
    refused = api.client.put(f"{BASE}/wishes", json=payload)
    assert refused.status_code == 409
    assert refused.json() == {"code": "week_published", "data": {}}
    assert api.client.put(f"{BASE}/wishes", json={"answers": []}).status_code == 422


def test_weekday_wish_and_week_note(api):
    assert api.client.put(f"{BASE}/weekday-wishes/4", json={"answer": "cannot"}).status_code == 204
    api.service.set_weekday_wish.assert_awaited_once_with(VOLUNTEER, 4, WishAnswer.CANNOT, ME)
    assert api.client.put(f"{BASE}/weekday-wishes/7", json={"answer": "can"}).status_code == 422
    response = api.client.put(f"{BASE}/weeks/2027-01-13/note", json={"note": "Bare fredag"})
    assert response.status_code == 204
    api.service.set_week_note.assert_awaited_once_with(VOLUNTEER, date(2027, 1, 13), "Bare fredag", ME)
    too_long = api.client.put(f"{BASE}/weeks/2027-01-13/note", json={"note": "x" * 281})
    assert too_long.status_code == 422


def test_a_renewed_session_comes_back_in_a_header(api, monkeypatch):
    monkeypatch.setattr(api.sessions, "maybe_renew", lambda _session: "fresh-token")
    api.service.get_volunteer_access.return_value = []
    response = api.client.get(f"{BASE}/groups")
    assert response.headers["X-Mobile-Card-Session-Token"] == "fresh-token"


def test_a_volunteer_turns_training_shifts_off_for_themselves(api):
    row = SimpleNamespace(
        group_id=1, place_kind=PlaceKind.SKIFTLEDER, status="approved", takes_trainees=True
    )
    api.qualifications.list_own_qualifications.return_value = [row]
    assert api.client.get(f"{BASE}/qualifications").json()[0]["takes_trainees"] is True
    api.qualifications.set_takes_trainees.return_value = SimpleNamespace(
        group_id=1, place_kind=PlaceKind.SKIFTLEDER, status="approved", takes_trainees=False
    )
    response = api.client.put(
        f"{BASE}/qualifications/1/skiftleder/takes-trainees", json={"takes_trainees": False}
    )
    assert response.json()["takes_trainees"] is False
    call = api.qualifications.set_takes_trainees.await_args.kwargs
    assert call["volunteer_id"] == VOLUNTEER and call["own_volunteer_id"] == VOLUNTEER
