"""Skiftlista for volunteers, in the app (kvarteret-internbevis).

Mounted at ``/api/v1/mobile-card/shifts``. Every call takes the app's session,
``Authorization: Bearer <mobile-card session token>``, like ``GET /mobile-card/me``, and may
return a renewed token in ``X-Mobile-Card-Session-Token``. A volunteer acts only for themselves.

The routes only translate: they call ``ShiftsService`` and return its results. Errors and
warnings are codes with data (see ``shifts_responses``); the app shows the text.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.shifts_responses import (
    SHIFTS_ERROR_RESPONSES,
    ShiftsErrorBody,
    ShiftsWarningBody,
    error_body,
    warning_bodies,
)
from app.dependencies import (
    get_mobile_card_service,
    get_qualifications_service,
    get_shifts_service,
)
from app.domain.mobile_card.errors import MobileCardInvalidAccessCodeError
from app.domain.mobile_card.service import MobileCardService
from app.domain.qualifications import errors as qualification_errors
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import InvalidInputError, NotFoundError, NotPermittedError
from app.domain.shifts.models import Actor, FreePlace, PlacementResult
from app.domain.shifts.service import ShiftsService
from app.domain.shifts.tables import WishAnswer

RENEWED_TOKEN_HEADER = "X-Mobile-Card-Session-Token"
OSLO = ZoneInfo("Europe/Oslo")
FREE_PLACES_DEFAULT_DAYS = 14
FREE_PLACES_MAX_DAYS = 62
MAX_WISHES = 400
MAX_TEXT = 280

router = APIRouter()


async def session_actor(
    response: Response,
    authorization: str | None = Header(default=None),
    mobile_card: MobileCardService = Depends(get_mobile_card_service),
) -> Actor:
    """Whoever is behind the app's session, with their volunteer profile if they have one.

    Someone on trial logs in with a session for their application. Starting the trial gave them a
    volunteer profile and a verv in the group, so they act as that volunteer and see their trial
    shift. The store review account, and a trial without a profile, have none."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token.")
    try:
        session = mobile_card.sessions.decode_token(authorization.split(" ", 1)[1])
    except MobileCardInvalidAccessCodeError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session is no longer valid.") from exc
    renewed = mobile_card.sessions.maybe_renew(session)
    if renewed:
        response.headers[RENEWED_TOKEN_HEADER] = renewed
    volunteer_id: int | None = None
    if session.is_review:
        volunteer_id = None
    elif session.person_id:
        volunteer_id = session.person_id
    elif session.trial_application_id is not None and mobile_card.trial_applicant_provider:
        trials = mobile_card.trial_applicant_provider
        trial = await trials.get_active_trial_applicant(session.trial_application_id)
        volunteer_id = (
            trial.volunteer_id
            if trial is not None
            # The trial ended and they became a volunteer, on an older session.
            else await trials.get_approved_volunteer_id(session.trial_application_id)
        )
    return Actor(auth_user_id=None, volunteer_id=volunteer_id)


async def volunteer_actor(actor: Annotated[Actor, Depends(session_actor)]) -> Actor:
    if actor.volunteer_id is None:
        raise NotPermittedError("Skiftlista is only for volunteers.")
    return actor


Volunteer = Annotated[Actor, Depends(volunteer_actor)]
Service = Annotated[ShiftsService, Depends(get_shifts_service)]

_ERRORS = {
    401: {"description": "Missing, invalid or expired session."},
    **SHIFTS_ERROR_RESPONSES,
}


def _vid(actor: Actor) -> int:
    assert actor.volunteer_id is not None
    return actor.volunteer_id


def _today() -> date:
    return datetime.now(OSLO).date()


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class GroupOut(_Out):
    group_id: int
    name: str


class FreePlaceOut(_Out):
    """The free places of one kind on one shift. ``place_id`` is the one to take."""

    place_id: int
    place_kind: PlaceKind
    shift_id: int
    group_id: int
    title: str
    # The title in English. Null: use the title.
    title_en: str | None = None
    venue: str
    starts_at: datetime
    ends_at: datetime
    free: int
    # Whether the volunteer may take one now, and if not, why, as codes.
    allowed: bool
    refusals: list[ShiftsErrorBody]
    # "take": take it with POST /places/{place_id}/placement. "request": ask for the shift by
    # answering "want" with PUT /wishes; a leader decides. Null: neither.
    action: Literal["take", "request"] | None
    # Whether the volunteer has asked for the shift already.
    requested: bool

    @classmethod
    def of(cls, place: FreePlace) -> FreePlaceOut:
        return cls(
            place_id=place.place_id,
            place_kind=place.place_kind,
            shift_id=place.shift_id,
            group_id=place.group_id,
            title=place.title,
            title_en=place.title_en,
            venue=place.venue,
            starts_at=place.starts_at,
            ends_at=place.ends_at,
            free=place.free,
            allowed=not place.refusals,
            refusals=[error_body(r) for r in place.refusals],
            action=place.action,
            requested=place.requested,
        )


class TrainingPartnerOut(_Out):
    name: str
    place_kind: PlaceKind


class OwnTrainingOut(_Out):
    # "trainer": the people they train; "trainee": who trains them (may be empty).
    role: Literal["trainer", "trainee"]
    people: list[TrainingPartnerOut]


class OwnPlacementOut(_Out):
    placement_id: int
    place_kind: PlaceKind
    shift_id: int
    group_id: int
    title: str
    # The title in English. Null: use the title.
    title_en: str | None = None
    venue: str
    starts_at: datetime
    ends_at: datetime
    # Set when a leader planned only part of the shift for this person.
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool
    # Set on a training shift.
    training: OwnTrainingOut | None = None


class PlacementOut(_Out):
    placement_id: int
    place_id: int
    shift_id: int
    volunteer_id: int
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool


class PlacementResultOut(_Out):
    placement: PlacementOut
    warnings: list[ShiftsWarningBody]


class CheckOut(_Out):
    """Whether the volunteer may take the place now, and what a leader would be warned about."""

    allowed: bool
    refusals: list[ShiftsErrorBody]
    warnings: list[ShiftsWarningBody]


class WishItemOut(_Out):
    shift_id: int
    group_id: int
    title: str
    # The title in English. Null: use the title.
    title_en: str | None = None
    starts_at: datetime
    ends_at: datetime
    answer: WishAnswer | None


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AbsenceIn(_In):
    message: str | None = Field(default=None, max_length=MAX_TEXT)


class WishIn(_In):
    shift_id: int
    answer: WishAnswer


class WishesIn(_In):
    answers: list[WishIn] = Field(min_length=1, max_length=MAX_WISHES)


class WeekdayWishIn(_In):
    answer: WishAnswer


class WeekNoteIn(_In):
    note: str | None = Field(default=None, max_length=MAX_TEXT)


def placement_result_out(result: PlacementResult) -> PlacementResultOut:
    return PlacementResultOut(
        placement=PlacementOut.model_validate(result.placement),
        warnings=warning_bodies(result.warnings),
    )


# Reading


@router.get(
    "/groups", response_model=list[GroupOut], operation_id="listShiftGroups", responses=_ERRORS
)
async def list_groups(
    actor: Annotated[Actor, Depends(session_actor)], service: Service
) -> list[GroupOut]:
    """The volunteer's own groups that use Skiftlista. Empty, also for a session without a
    volunteer profile: the app hides Skiftlista."""
    if actor.volunteer_id is None:
        return []
    groups = await service.get_volunteer_access(actor.volunteer_id, actor)
    return [GroupOut.model_validate(g) for g in groups]


@router.get(
    "/free-places",
    response_model=list[FreePlaceOut],
    operation_id="listFreeShiftPlaces",
    responses=_ERRORS,
)
async def list_free_places(
    actor: Volunteer,
    service: Service,
    first: date | None = None,
    last: date | None = None,
) -> list[FreePlaceOut]:
    """Places nobody holds in published weeks of the volunteer's groups, from ``first`` (default
    today) to ``last`` (default two weeks on), at most 62 days. One row per shift and place
    kind, with how many are free and whether the volunteer may take one."""
    first = first or _today()
    last = last or first + timedelta(days=FREE_PLACES_DEFAULT_DAYS - 1)
    if last < first:
        raise InvalidInputError("last", "must not be before first")
    if (last - first).days >= FREE_PLACES_MAX_DAYS:
        raise InvalidInputError("last", f"at most {FREE_PLACES_MAX_DAYS} days")
    places = await service.list_free_places(_vid(actor), first, last, actor)
    return [FreePlaceOut.of(p) for p in places]


@router.get(
    "/placements",
    response_model=list[OwnPlacementOut],
    operation_id="listMyShiftPlacements",
    responses=_ERRORS,
)
async def list_placements(actor: Volunteer, service: Service) -> list[OwnPlacementOut]:
    """The volunteer's shifts in published weeks that have not ended."""
    placements = await service.list_placements(_vid(actor), actor)
    return [OwnPlacementOut.model_validate(p) for p in placements]


@router.get(
    "/places/{place_id}/check",
    response_model=CheckOut,
    operation_id="checkShiftPlace",
    responses=_ERRORS,
)
async def check_place(actor: Volunteer, service: Service, place_id: int) -> CheckOut:
    """What would happen if the volunteer took the place. Nothing is changed."""
    check = await service.check_placement(place_id, _vid(actor), actor)
    return CheckOut(
        allowed=not check.refusals,
        refusals=[error_body(r) for r in check.refusals],
        warnings=warning_bodies(check.warnings),
    )


# Placing


@router.post(
    "/places/{place_id}/placement",
    status_code=status.HTTP_201_CREATED,
    response_model=PlacementResultOut,
    operation_id="takeShiftPlace",
    responses=_ERRORS,
)
async def take_place(actor: Volunteer, service: Service, place_id: int) -> PlacementResultOut:
    """Take a free place in a published week. The volunteer's answer for the shift becomes want."""
    return placement_result_out(await service.place_volunteer(place_id, _vid(actor), actor))


@router.post(
    "/placements/{placement_id}/absence",
    response_model=PlacementOut,
    operation_id="reportShiftAbsence",
    responses=_ERRORS,
)
async def report_absence(
    actor: Volunteer, service: Service, placement_id: int, payload: AbsenceIn | None = None
) -> PlacementOut:
    """The volunteer cannot come. They stay responsible until someone else takes the place."""
    message = payload.message if payload else None
    return PlacementOut.model_validate(
        await service.report_absence(placement_id, actor, message)
    )


@router.delete(
    "/placements/{placement_id}/absence",
    response_model=PlacementOut,
    operation_id="withdrawShiftAbsence",
    responses=_ERRORS,
)
async def withdraw_absence(actor: Volunteer, service: Service, placement_id: int) -> PlacementOut:
    """The volunteer can come after all."""
    return PlacementOut.model_validate(await service.withdraw_absence(placement_id, actor))


# Wishes and weeks


@router.get(
    "/wishes", response_model=list[WishItemOut], operation_id="listShiftWishes", responses=_ERRORS
)
async def list_wishes(
    actor: Volunteer,
    service: Service,
    month: Annotated[
        str | None,
        Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="YYYY-MM; default this month"),
    ] = None,
) -> list[WishItemOut]:
    """The month's shifts in draft weeks of the volunteer's groups, with their answers."""
    first = date.fromisoformat(f"{month}-01") if month else _today().replace(day=1)
    items = await service.list_wishes(_vid(actor), first, actor)
    return [WishItemOut.model_validate(i) for i in items]


@router.put(
    "/wishes",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="setShiftWishes",
    responses=_ERRORS,
)
async def set_wishes(actor: Volunteer, service: Service, payload: WishesIn) -> Response:
    """Answer want, can or cannot for up to 400 shifts. All or nothing."""
    answers = [(item.shift_id, item.answer) for item in payload.answers]
    await service.set_wishes(_vid(actor), answers, actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/weekday-wishes/{weekday}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="setShiftWeekdayWish",
    responses=_ERRORS,
)
async def set_weekday_wish(
    actor: Volunteer,
    service: Service,
    payload: WeekdayWishIn,
    weekday: int = Path(ge=0, le=6, description="0 is Monday, 6 is Sunday"),
) -> Response:
    """The volunteer's usual answer for a weekday this semester, used where a shift has none."""
    await service.set_weekday_wish(_vid(actor), weekday, payload.answer, actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class WorkBarOut(_Out):
    group_id: int
    name: str


class WorkBarsOut(_Out):
    # The bars a board member may work in; empty for everyone else.
    choices: list[WorkBarOut]
    # Those they work in: there they answer like the bar's own members.
    chosen: list[int]


class WorkBarsIn(_In):
    group_ids: list[int] = Field(max_length=50)


@router.get(
    "/work-bars",
    response_model=WorkBarsOut,
    operation_id="getMyShiftWorkBars",
    responses=_ERRORS,
)
async def get_work_bars(actor: Volunteer, service: Service) -> WorkBarsOut:
    """For a board member: the bars they work in, and those they may choose."""
    return WorkBarsOut.model_validate(await service.get_work_bars(_vid(actor), actor))


@router.put(
    "/work-bars",
    response_model=WorkBarsOut,
    operation_id="setMyShiftWorkBars",
    responses=_ERRORS,
)
async def set_work_bars(
    actor: Volunteer, service: Service, payload: WorkBarsIn
) -> WorkBarsOut:
    """For a board member: choose the bars you work in."""
    return WorkBarsOut.model_validate(
        await service.set_work_bars(_vid(actor), payload.group_ids, actor)
    )


@router.put(
    "/weeks/{week}/note",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="setShiftWeekNote",
    responses=_ERRORS,
)
async def set_week_note(
    actor: Volunteer, service: Service, week: date, payload: WeekNoteIn
) -> Response:
    """A comment for the week for the volunteer's leaders, for example "only Friday this week".
    Any day of the week will do. An empty note removes it."""
    await service.set_week_note(_vid(actor), week, payload.note, actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Training


class OwnQualificationOut(_Out):
    group_id: int
    place_kind: PlaceKind
    status: QualificationStatus
    # Takes training shifts for this place kind: as skiftleder, training a skiftleder; as
    # skjenker or kokk, training new members.
    takes_trainees: bool


class TakesTraineesIn(_In):
    takes_trainees: bool


Qualifications = Annotated[QualificationsService, Depends(get_qualifications_service)]


@router.get(
    "/qualifications",
    response_model=list[OwnQualificationOut],
    operation_id="listMyShiftQualifications",
    responses=_ERRORS,
)
async def list_qualifications(
    actor: Volunteer, qualifications: Qualifications
) -> list[OwnQualificationOut]:
    """The volunteer's own qualifications, with whether they take training shifts."""
    rows = await qualifications.list_own_qualifications(_vid(actor))
    return [OwnQualificationOut.model_validate(q) for q in rows]


@router.put(
    "/qualifications/{group_id}/{place_kind}/takes-trainees",
    response_model=OwnQualificationOut,
    operation_id="setMyShiftTakesTrainees",
    responses=_ERRORS,
)
async def set_takes_trainees(
    actor: Volunteer,
    qualifications: Qualifications,
    group_id: int,
    place_kind: PlaceKind,
    payload: TakesTraineesIn,
) -> OwnQualificationOut:
    """Turn training shifts on or off for yourself. On from the start."""
    try:
        saved = await qualifications.set_takes_trainees(
            volunteer_id=_vid(actor),
            place_kind=place_kind,
            group_id=group_id,
            takes_trainees=payload.takes_trainees,
            own_volunteer_id=_vid(actor),
        )
    except qualification_errors.QualificationNotFoundError as exc:
        raise NotFoundError("Qualification", group_id) from exc
    return OwnQualificationOut.model_validate(saved)
