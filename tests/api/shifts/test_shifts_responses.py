"""Errors and warnings become codes the app and the leader page can translate."""

import inspect
from datetime import date

from app.api.v1.shifts_responses import code_of, error_body, status_of, warning_body
from app.domain.shifts import errors
from app.domain.shifts.errors import (
    ConfirmationRequiredError,
    GroupNotEnabledError,
    InvalidInputError,
    NoLongerAllowedWarning,
    NotFoundError,
    NotPermittedError,
    NotQualifiedError,
    PrerequisiteNotMetError,
    ShiftsError,
    WeekChangedError,
)


def _error_classes() -> list[type[ShiftsError]]:
    return [
        cls
        for _, cls in inspect.getmembers(errors, inspect.isclass)
        if issubclass(cls, ShiftsError) and cls is not ShiftsError
    ]


def test_every_error_has_its_own_snake_case_code() -> None:
    codes = [code_of(cls) for cls in _error_classes()]
    assert len(codes) == 20
    assert len(set(codes)) == len(codes)
    assert all(code == code.lower() and " " not in code for code in codes)
    assert code_of(PrerequisiteNotMetError) == "prerequisite_not_met"


def test_status_codes() -> None:
    assert status_of(NotPermittedError()) == 403
    assert status_of(GroupNotEnabledError(2)) == 403
    assert status_of(NotFoundError("Shift", 1)) == 404
    assert status_of(InvalidInputError("note", "too long")) == 422
    assert status_of(WeekChangedError(5)) == 409


def test_errors_carry_their_data() -> None:
    body = error_body(PrerequisiteNotMetError(course_id=3))
    assert body.model_dump() == {"code": "prerequisite_not_met", "data": {"course_id": 3}}
    assert error_body(WeekChangedError(5)).data == {"version": 5}


def test_a_refusal_inside_a_warning_is_a_code_too() -> None:
    warning = NoLongerAllowedWarning(31, 7, PrerequisiteNotMetError(3))
    body = warning_body(warning)
    assert body.severity == "problem"
    assert body.data["refusal"] == {
        "code": "prerequisite_not_met",
        "data": {"course_id": 3},
    }


def test_a_confirmation_lists_every_reason_as_a_code() -> None:
    error = ConfirmationRequiredError([NotQualifiedError("skjenker"), PrerequisiteNotMetError(3)])
    assert error_body(error).model_dump() == {
        "code": "confirmation_required",
        "data": {
            "reasons": [
                {"code": "not_qualified", "data": {"place_kind": "skjenker"}},
                {"code": "prerequisite_not_met", "data": {"course_id": 3}},
            ]
        },
    }
    assert status_of(error) == 409


def test_dates_are_iso_strings() -> None:
    from app.domain.shifts.errors import MultipleShiftsOnDayWarning

    assert warning_body(MultipleShiftsOnDayWarning(7, date(2027, 1, 15))).data == {
        "volunteer_id": 7,
        "day": "2027-01-15",
    }
