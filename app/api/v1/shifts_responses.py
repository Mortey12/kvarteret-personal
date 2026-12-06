"""What Skiftlista's API sends for errors and warnings: codes and data, never text.

The app and the leader page turn a code into Norwegian or English, so the API stays the same in
both languages. An error is ``{"code": "not_qualified", "data": {"place_kind": "skjenker", ...}}``
and a warning also has ``severity``. The code is the class name without ``Error`` or
``Warning``, in snake case, and the data is the fields the error or warning carries.

Status codes: 403 when the actor may not do it, 404 when the thing is not there (or the actor may
not see it), 422 for a wrong value, and 409 when a rule says no.
"""

from __future__ import annotations

import re
from dataclasses import fields
from datetime import date, datetime
from enum import Enum
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.db.session import rollback_request_session
from app.domain.shifts.errors import (
    GroupNotEnabledError,
    InvalidInputError,
    NotFoundError,
    NotPermittedError,
    Severity,
    ShiftsError,
    ShiftWarning,
    severity,
)


class ShiftsErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    data: dict[str, Any]


class ShiftsWarningBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Severity
    data: dict[str, Any]


_STATUS: list[tuple[type[ShiftsError], int]] = [
    (NotPermittedError, status.HTTP_403_FORBIDDEN),
    (GroupNotEnabledError, status.HTTP_403_FORBIDDEN),
    (NotFoundError, status.HTTP_404_NOT_FOUND),
    (InvalidInputError, 422),
]

SHIFTS_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {"model": ShiftsErrorBody, "description": "Not permitted, or the group is not enabled."},
    404: {"model": ShiftsErrorBody, "description": "Not found, or not visible to the caller."},
    409: {"model": ShiftsErrorBody, "description": "A rule refuses this; the code says which."},
    422: {"model": ShiftsErrorBody, "description": "A value is wrong; data.field says which."},
}

_SUFFIX = re.compile(r"(Error|Warning)$")
_WORD = re.compile(r"(?<!^)(?=[A-Z])")


def code_of(kind: type) -> str:
    """``NotQualifiedError`` -> ``not_qualified``."""
    return _WORD.sub("_", _SUFFIX.sub("", kind.__name__)).lower()


def status_of(error: ShiftsError) -> int:
    for kind, code in _STATUS:
        if isinstance(error, kind):
            return code
    return status.HTTP_409_CONFLICT


def _plain(value: Any) -> Any:
    if isinstance(value, ShiftsError):
        return error_body(value).model_dump()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def error_body(error: ShiftsError) -> ShiftsErrorBody:
    return ShiftsErrorBody(
        code=code_of(type(error)),
        data={name: _plain(value) for name, value in vars(error).items()},
    )


def warning_body(warning: ShiftWarning) -> ShiftsWarningBody:
    return ShiftsWarningBody(
        code=code_of(type(warning)),
        severity=severity(warning),
        data={f.name: _plain(getattr(warning, f.name)) for f in fields(warning)},
    )


def warning_bodies(warnings: list[ShiftWarning]) -> list[ShiftsWarningBody]:
    return [warning_body(w) for w in warnings]


async def _handle(_request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ShiftsError)
    # The request's unit of work commits whenever a response comes back, and this handler turns
    # the error into one. Roll back first, so a refusal never leaves half of a change behind.
    await rollback_request_session()
    return JSONResponse(
        error_body(error).model_dump(mode="json"),
        status_code=status_of(error),
        headers={"Cache-Control": "private, no-store"},
    )


def install_shifts_error_handler(app: FastAPI) -> None:
    app.add_exception_handler(ShiftsError, _handle)
