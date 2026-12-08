"""Skiftlista for leaders: the board on the leader page (samfunnetibergen apps/web).

Mounted at ``/api/v1/shifts``. The leader page's server forwards the browser's Personal session
cookie, like ``/api/v1/me/statistikk-tilgang``. Admin plans every group; Gruppeadmin plans the
groups they lead and the groups below them.

Writes are protected in two ways, because Personal skips its CSRF check under ``/api/``:

- Every POST, PUT and DELETE must carry ``X-Skiftlista-Client``. A page on another site cannot
  send a custom header with the cookie: there is no CORS here, so the browser refuses.
- A write that changes a week may send ``If-Match: <version>`` from the week it read. If someone
  else changed the week in between, it is refused with ``week_changed`` and the new version.
  Every change to a week answers with the week's new version as ``ETag``.

The routes only translate: they call ``ShiftsService`` (and ``QualificationsService`` for
training) and return codes and data. The page shows the text, in Norwegian or English.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.mobile_shifts import (
    MAX_TEXT,
    AbsenceIn,
    CheckOut,
    PlacementOut,
    PlacementResultOut,
    placement_result_out,
)
from app.api.v1.shifts_responses import (
    SHIFTS_ERROR_RESPONSES,
    ShiftsWarningBody,
    error_body,
    warning_bodies,
)
from app.auth.models import AuthenticatedUser
from app.auth.roles import UserRole
from app.auth.cookies import SessionCookieSigner
from app.auth.logout import end_session
from app.config import Settings
from app.dependencies import (
    get_current_user,
    get_qualifications_service,
    get_session_cookie_signer,
    get_session_store,
    get_settings as get_app_settings,
    get_shifts_service,
    get_volunteer_applications_service,
)
from app.domain.volunteer_applications.service import VolunteerApplicationsService
from app.web.cookies import resolve_cookie_domain
from app.domain.qualifications import errors as qualification_errors
from app.domain.qualifications.models import Actor as QualificationActor
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import InvalidInputError, NotFoundError, NotPermittedError
from app.domain.shifts.models import (
    Actor,
    AnswerStatus,
    GroupSettings,
    PlacementView,
    ShiftView,
    Template,
    Week,
)
from app.domain.shifts.service import ShiftsService
from app.domain.shifts.tables import WeekState, WishAnswer

CLIENT_HEADER = "X-Skiftlista-Client"
_WRITES = {"POST", "PUT", "PATCH", "DELETE"}


async def require_client_header(request: Request) -> None:
    if request.method in _WRITES and not request.headers.get(CLIENT_HEADER):
        raise NotPermittedError(f"A write must carry {CLIENT_HEADER}.")


router = APIRouter(dependencies=[Depends(require_client_header)])


async def leader_actor(
    user: AuthenticatedUser | None = Depends(get_current_user),
) -> Actor:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required.")
    if user.role == UserRole.ADMIN:
        return Actor(auth_user_id=user.auth_user_id, is_admin=True)
    if user.role == UserRole.GROUP_ADMIN:
        return Actor(auth_user_id=user.auth_user_id)
    raise NotPermittedError("Only Admin and Gruppeadmin plan shifts.")


Leader = Annotated[Actor, Depends(leader_actor)]
Service = Annotated[ShiftsService, Depends(get_shifts_service)]
Qualifications = Annotated[QualificationsService, Depends(get_qualifications_service)]
IfMatch = Annotated[str | None, Header(alias="If-Match")]

_ERRORS = {
    401: {"description": "No Personal session."},
    **SHIFTS_ERROR_RESPONSES,
}


def _version(if_match: str | None) -> int | None:
    """The week version from ``If-Match``: ``5``, ``"5"`` or ``W/"5"``."""
    if if_match is None:
        return None
    value = if_match.strip().removeprefix("W/").strip('"')
    if not value.isdigit():
        raise InvalidInputError("If-Match", "must be the week version")
    return int(value)


def _etag(response: Response, version: int | None) -> None:
    """Every change to a week answers with the week's new version as ``ETag``, so the page can
    send it as ``If-Match`` with the next change without reading the week again."""
    if version is not None:
        response.headers["ETag"] = f'"{version}"'


def _no_content(version: int | None = None) -> Response:
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _etag(response, version)
    return response


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Reading


class GroupOut(_Out):
    group_id: int
    name: str
    # The leader has a verv here this semester: the board opens on it.
    own: bool = False


class WeekStatusOut(_Out):
    week_start: date
    state: WeekState
    changed_after_publish: bool
    # After publishing or unpublishing: the week's new version.
    version: int | None = None


class PlacementViewOut(_Out):
    placement_id: int
    place_id: int
    volunteer_id: int
    name: str
    arrives_at: datetime | None
    leaves_at: datetime | None
    absent: bool
    absence_message: str | None
    wish: WishAnswer | None
    warnings: list[ShiftsWarningBody]


class PlaceViewOut(_Out):
    place_id: int
    place_kind: PlaceKind
    position: int
    placements: list[PlacementViewOut]


class WishCountsOut(_Out):
    want: int
    can: int
    cannot: int
    unanswered: int


class ShiftViewOut(_Out):
    shift_id: int
    group_id: int
    title: str
    # The title in English. Null: use the title.
    title_en: str | None = None
    venue: str
    starts_at: datetime
    ends_at: datetime
    cancelled: bool
    places: list[PlaceViewOut]
    wish_counts: WishCountsOut
    warnings: list[ShiftsWarningBody]
    # Volunteers who asked for the shift after the week was published and are not on it.
    requested_by: list[int]


class WeekOut(_Out):
    group_id: int
    week_start: date
    state: WeekState
    # Send it back as If-Match with a change.
    version: int
    changed_after_publish_at: datetime | None
    shifts: list[ShiftViewOut]


def _placement_view(p: PlacementView) -> PlacementViewOut:
    return PlacementViewOut(
        placement_id=p.placement_id,
        place_id=p.place_id,
        volunteer_id=p.volunteer_id,
        name=p.name,
        arrives_at=p.arrives_at,
        leaves_at=p.leaves_at,
        absent=p.absent,
        absence_message=p.absence_message,
        wish=p.wish,
        warnings=warning_bodies(p.warnings),
    )


def _shift_view(s: ShiftView) -> ShiftViewOut:
    return ShiftViewOut(
        shift_id=s.shift_id,
        group_id=s.group_id,
        title=s.title,
        title_en=s.title_en,
        venue=s.venue,
        starts_at=s.starts_at,
        ends_at=s.ends_at,
        cancelled=s.cancelled,
        places=[
            PlaceViewOut(
                place_id=place.place_id,
                place_kind=place.place_kind,
                position=place.position,
                placements=[_placement_view(p) for p in place.placements],
            )
            for place in s.places
        ],
        wish_counts=WishCountsOut.model_validate(s.wish_counts),
        warnings=warning_bodies(s.warnings),
        requested_by=s.requested_by,
    )


def _week(week: Week, response: Response | None = None) -> WeekOut:
    if response is not None:
        response.headers["ETag"] = f'"{week.version}"'
        response.headers["Cache-Control"] = "private, no-store"
    return WeekOut(
        group_id=week.group_id,
        week_start=week.week_start,
        state=week.state,
        version=week.version,
        changed_after_publish_at=week.changed_after_publish_at,
        shifts=[_shift_view(s) for s in week.shifts],
    )


class TrainingOut(_Out):
    place_kind: PlaceKind
    done: int
    required: int
    ready: bool


class TrialOut(_Out):
    ends_on: date
    has_trial_shift: bool


class MissingCourseOut(_Out):
    course_id: int
    name: str


class PoolMemberOut(_Out):
    volunteer_id: int
    name: str
    # The group of their verv; people from other bars are marked with where they belong.
    member_of: int
    qualifications: dict[PlaceKind, QualificationStatus]
    shifts_this_week: int
    shifts_this_month: int
    minutes_this_week: int
    busy_days: list[date]
    answer_status: AnswerStatus
    training: list[TrainingOut]
    # Answer per shift id in the week.
    wishes: dict[int, WishAnswer]
    week_off: bool
    week_note: str | None
    # Set while on trial: they need a trial shift before ``ends_on``.
    trial: TrialOut | None
    # Required courses with no valid completion this week.
    missing_courses: list[MissingCourseOut]
    # The place kinds they take training shifts for: skiftleder (training skiftledere),
    # skjenker or kokk (training new members).
    trains: list[PlaceKind]
    # For a board member (a verv in the pool group itself): the bars they work in, where they
    # are expected to answer. Null for everyone else.
    work_bars: list[int] | None = None


class SuggestionOut(_Out):
    place_id: int
    shift_id: int
    volunteer_id: int
    # Why: their answer, and how many shifts they have had this semester.
    answer: WishAnswer
    shifts_so_far: int
    # "trainee" or "trainer" on a training shift.
    role: str | None = None


class MeOut(_Out):
    """Who is logged in, for the leader page's top bar: the same links as Personal's own."""

    name: str
    # Admin: Admin-kontoer and E-post. Admin or Gruppeadmin: Søknader.
    admin: bool
    manages: bool
    pending_applications: int


@router.get("/me", response_model=MeOut, operation_id="getLeaderMe", responses=_ERRORS)
async def me(
    actor: Leader,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    applications: Annotated[VolunteerApplicationsService, Depends(get_volunteer_applications_service)],
) -> MeOut:
    """The logged-in leader's name and which of Personal's links they get."""
    manages = user.role in {UserRole.ADMIN, UserRole.GROUP_ADMIN}
    pending = 0
    if manages:
        try:
            pending = await applications.count_pending_volunteer_applications()
        except Exception:
            # The count is a badge; the bar works without it, as in Personal.
            pending = 0
    return MeOut(
        name=user.display_name or user.username,
        admin=user.role == UserRole.ADMIN,
        manages=manages,
        pending_applications=pending,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="logOutLeader",
    responses=_ERRORS,
)
async def log_out(
    request: Request,
    user: Annotated[AuthenticatedUser | None, Depends(get_current_user)],
    signer: Annotated[SessionCookieSigner, Depends(get_session_cookie_signer)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    session_store: Annotated[object, Depends(get_session_store)],
) -> Response:
    """Logg ut from the leader page: the same as Personal's /logout. Personal's form needs a CSRF
    token only its own pages have; this one is protected by the client header instead."""
    await end_session(request, user, signer, settings.session_cookie_name, session_store)
    response = _no_content()
    cookie_domain = resolve_cookie_domain(request, settings.session_cookie_domain)
    response.delete_cookie(
        settings.session_cookie_name, **({"domain": cookie_domain} if cookie_domain else {})
    )
    return response


@router.get("/groups", response_model=list[GroupOut], operation_id="listLeaderShiftGroups", responses=_ERRORS)
async def list_groups(actor: Leader, service: Service) -> list[GroupOut]:
    """The groups using Skiftlista that the leader may plan, and which is their own bar. Empty:
    no access to the board."""
    home = await service.leader_home_groups(actor)
    return [
        GroupOut(group_id=g.group_id, name=g.name, own=g.group_id in home)
        for g in await service.list_manageable_groups(actor)
    ]


@router.get(
    "/groups/{group_id}/weeks",
    response_model=list[WeekStatusOut],
    operation_id="listShiftWeekStates",
    responses=_ERRORS,
)
async def list_week_states(
    actor: Leader, service: Service, group_id: int, first: date, last: date
) -> list[WeekStatusOut]:
    """State per week, for the strip at the top of the board. At most 26 weeks."""
    weeks = await service.list_week_states(group_id, first, last, actor)
    return [WeekStatusOut.model_validate(w) for w in weeks]


@router.get(
    "/groups/{group_id}/weeks/{week}",
    response_model=WeekOut,
    operation_id="getShiftWeek",
    responses=_ERRORS,
)
async def get_week(
    actor: Leader, service: Service, response: Response, group_id: int, week: date
) -> WeekOut:
    """The board: the week's shifts, places, who is on them and the warnings. Any day of the
    week will do."""
    return _week(await service.get_week(group_id, week, actor), response)


@router.get(
    "/groups/{group_id}/weeks/{week}/pool",
    response_model=list[PoolMemberOut],
    operation_id="getShiftPool",
    responses=_ERRORS,
)
async def get_pool(actor: Leader, service: Service, group_id: int, week: date) -> list[PoolMemberOut]:
    """Who the leader may place this week, people on trial first, then the group's own."""
    return [PoolMemberOut.model_validate(m) for m in await service.get_pool(group_id, week, actor)]


@router.get(
    "/groups/{group_id}/weeks/{week}/suggestions",
    response_model=list[SuggestionOut],
    operation_id="suggestShiftPlacements",
    responses=_ERRORS,
)
async def suggest(actor: Leader, service: Service, group_id: int, week: date) -> list[SuggestionOut]:
    """Suggested people for the week's free places. Nothing is placed."""
    suggestions = await service.suggest_placements(group_id, week, actor)
    return [SuggestionOut.model_validate(s) for s in suggestions]


# The week's state


class CopyWeekIn(_In):
    from_week: date


@router.post(
    "/groups/{group_id}/weeks/{week}/publish",
    response_model=WeekStatusOut,
    operation_id="publishShiftWeek",
    responses=_ERRORS,
)
async def publish(
    actor: Leader,
    service: Service,
    response: Response,
    group_id: int,
    week: date,
    if_match: IfMatch = None,
) -> WeekStatusOut:
    """Volunteers see the week's placements and may take free places."""
    result = await service.publish_week(group_id, week, actor, expected_version=_version(if_match))
    _etag(response, result.version)
    return WeekStatusOut.model_validate(result)


@router.post(
    "/groups/{group_id}/weeks/{week}/unpublish",
    response_model=WeekStatusOut,
    operation_id="unpublishShiftWeek",
    responses=_ERRORS,
)
async def unpublish(
    actor: Leader,
    service: Service,
    response: Response,
    group_id: int,
    week: date,
    if_match: IfMatch = None,
) -> WeekStatusOut:
    """Back to draft, before the week starts."""
    result = await service.unpublish_week(group_id, week, actor, expected_version=_version(if_match))
    _etag(response, result.version)
    return WeekStatusOut.model_validate(result)


@router.post(
    "/groups/{group_id}/weeks/{week}/copy",
    response_model=WeekOut,
    operation_id="copyShiftWeek",
    responses=_ERRORS,
)
async def copy_week(
    actor: Leader, service: Service, response: Response, group_id: int, week: date, payload: CopyWeekIn
) -> WeekOut:
    """Copy who works where from ``from_week`` to this draft week, where the rules allow."""
    return _week(await service.copy_week(group_id, payload.from_week, week, actor), response)


# Placing


class PlaceIn(_In):
    volunteer_id: int
    # The leader confirms the red warnings that may be confirmed.
    override: bool = False


class MoveIn(_In):
    place_id: int
    # Swap with the one person on the target place.
    exchange: bool = False
    # The leader confirms what the rules refuse about the person, as when placing.
    override: bool = False


class TimesIn(_In):
    # Null: from the start, or to the end, of the shift.
    arrives_at: datetime | None = None
    leaves_at: datetime | None = None


@router.get(
    "/places/{place_id}/check",
    response_model=CheckOut,
    operation_id="checkShiftPlacement",
    responses=_ERRORS,
)
async def check(actor: Leader, service: Service, place_id: int, volunteer_id: int) -> CheckOut:
    """What would happen if the leader placed the volunteer here. Nothing is changed."""
    result = await service.check_placement(place_id, volunteer_id, actor)
    return CheckOut(
        allowed=not result.refusals,
        refusals=[error_body(r) for r in result.refusals],
        warnings=warning_bodies(result.warnings),
    )


@router.post(
    "/places/{place_id}/placements",
    status_code=status.HTTP_201_CREATED,
    response_model=PlacementResultOut,
    operation_id="placeShiftVolunteer",
    responses=_ERRORS,
)
async def place(
    actor: Leader,
    service: Service,
    response: Response,
    place_id: int,
    payload: PlaceIn,
    if_match: IfMatch = None,
) -> PlacementResultOut:
    result = await service.place_volunteer(
        place_id,
        payload.volunteer_id,
        actor,
        override=payload.override,
        expected_version=_version(if_match),
    )
    _etag(response, result.placement.week_version)
    return placement_result_out(result)


@router.delete(
    "/placements/{placement_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeShiftPlacement",
    responses=_ERRORS,
)
async def remove(
    actor: Leader, service: Service, placement_id: int, if_match: IfMatch = None
) -> Response:
    version = await service.remove_placement(
        placement_id, actor, expected_version=_version(if_match)
    )
    return _no_content(version)


@router.post(
    "/placements/{placement_id}/move",
    response_model=PlacementResultOut,
    operation_id="moveShiftPlacement",
    responses=_ERRORS,
)
async def move(
    actor: Leader,
    service: Service,
    response: Response,
    placement_id: int,
    payload: MoveIn,
    if_match: IfMatch = None,
) -> PlacementResultOut:
    result = await service.move_placement(
        placement_id,
        payload.place_id,
        actor,
        exchange=payload.exchange,
        override=payload.override,
        expected_version=_version(if_match),
    )
    _etag(response, result.placement.week_version)
    return placement_result_out(result)


@router.put(
    "/placements/{placement_id}/times",
    response_model=PlacementResultOut,
    operation_id="setShiftPlacementTimes",
    responses=_ERRORS,
)
async def set_times(
    actor: Leader,
    service: Service,
    response: Response,
    placement_id: int,
    payload: TimesIn,
    if_match: IfMatch = None,
) -> PlacementResultOut:
    """Plan only part of the shift for this person, for example from 21:00."""
    result = await service.set_placement_times(
        placement_id,
        payload.arrives_at,
        payload.leaves_at,
        actor,
        expected_version=_version(if_match),
    )
    _etag(response, result.placement.week_version)
    return placement_result_out(result)


@router.post(
    "/placements/{placement_id}/absence",
    response_model=PlacementOut,
    operation_id="reportShiftAbsenceForVolunteer",
    responses=_ERRORS,
)
async def report_absence(
    actor: Leader,
    service: Service,
    response: Response,
    placement_id: int,
    payload: AbsenceIn | None = None,
) -> PlacementOut:
    message = payload.message if payload else None
    placement = await service.report_absence(placement_id, actor, message)
    _etag(response, placement.week_version)
    return PlacementOut.model_validate(placement)


@router.delete(
    "/placements/{placement_id}/absence",
    response_model=PlacementOut,
    operation_id="withdrawShiftAbsenceForVolunteer",
    responses=_ERRORS,
)
async def withdraw_absence(
    actor: Leader, service: Service, response: Response, placement_id: int
) -> PlacementOut:
    placement = await service.withdraw_absence(placement_id, actor)
    _etag(response, placement.week_version)
    return PlacementOut.model_validate(placement)


# A volunteer's week


class VolunteerWeekIn(_In):
    # Leave out what should not change.
    off: bool | None = None
    note: str | None = Field(default=None, max_length=MAX_TEXT)


@router.put(
    "/volunteers/{volunteer_id}/weeks/{week}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="setShiftVolunteerWeek",
    responses=_ERRORS,
)
async def set_volunteer_week(
    actor: Leader, service: Service, volunteer_id: int, week: date, payload: VolunteerWeekIn
) -> Response:
    """A week off agreed with the volunteer, and a note for the week. Only the volunteer's own
    leaders may do this."""
    if payload.off is not None:
        await service.set_week_off(volunteer_id, week, payload.off, actor)
    if "note" in payload.model_fields_set:
        await service.set_week_note(volunteer_id, week, payload.note, actor)
    return _no_content()


class WorkBarOut(_Out):
    group_id: int
    name: str


class WorkBarsOut(_Out):
    # The bars they may choose: those under the pool group they hold a verv in.
    choices: list[WorkBarOut]
    chosen: list[int]


class WorkBarsIn(_In):
    group_ids: list[int] = Field(max_length=50)


@router.get(
    "/volunteers/{volunteer_id}/work-bars",
    response_model=WorkBarsOut,
    operation_id="getShiftWorkBars",
    responses=_ERRORS,
)
async def get_work_bars(actor: Leader, service: Service, volunteer_id: int) -> WorkBarsOut:
    """The bars a board member works in, and those they may choose."""
    return WorkBarsOut.model_validate(await service.get_work_bars(volunteer_id, actor))


@router.put(
    "/volunteers/{volunteer_id}/work-bars",
    response_model=WorkBarsOut,
    operation_id="setShiftWorkBars",
    responses=_ERRORS,
)
async def set_work_bars(
    actor: Leader, service: Service, volunteer_id: int, payload: WorkBarsIn
) -> WorkBarsOut:
    """Sets the bars a board member works in. Only their own leaders may do this."""
    return WorkBarsOut.model_validate(
        await service.set_work_bars(volunteer_id, payload.group_ids, actor)
    )


# Shifts


class AddPlaceIn(_In):
    place_kind: PlaceKind


class AddedPlaceOut(_Out):
    place_id: int


@router.post(
    "/shifts/{shift_id}/places",
    status_code=status.HTTP_201_CREATED,
    response_model=AddedPlaceOut,
    operation_id="addShiftPlace",
    responses=_ERRORS,
)
async def add_place(
    actor: Leader,
    service: Service,
    response: Response,
    shift_id: int,
    payload: AddPlaceIn,
    if_match: IfMatch = None,
) -> AddedPlaceOut:
    place_id = await service.add_place(
        shift_id, payload.place_kind, actor, expected_version=_version(if_match)
    )
    _etag(response, await service.week_version_of_shift(shift_id, actor))
    return AddedPlaceOut(place_id=place_id)


@router.delete(
    "/places/{place_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeShiftPlace",
    responses=_ERRORS,
)
async def remove_place(
    actor: Leader, service: Service, place_id: int, if_match: IfMatch = None
) -> Response:
    """Only a free place, and a shift keeps at least two."""
    version = await service.remove_place(place_id, actor, expected_version=_version(if_match))
    return _no_content(version)


@router.post(
    "/shifts/{shift_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="cancelShift",
    responses=_ERRORS,
)
async def cancel(
    actor: Leader, service: Service, shift_id: int, if_match: IfMatch = None
) -> Response:
    version = await service.cancel_shift(shift_id, actor, expected_version=_version(if_match))
    return _no_content(version)


# Setting up


class GroupSettingsBody(_Out):
    enabled: bool
    # Whose members make up the pool: this group or a group above it, with the groups below it.
    pool_group_id: int | None
    training_shifts_needed: int = 3


class TemplateBody(_Out):
    template_id: int | None = None
    venue_id: int
    title: str = Field(min_length=1, max_length=100)
    # Optional, for those who use Skiftlista in English.
    title_en: str | None = Field(default=None, max_length=100)
    weekday: int = Field(ge=0, le=6)
    start_time: time
    end_time: time
    active: bool = True
    places: list[PlaceKind]


class ClosedPeriodIn(_In):
    starts_on: date
    ends_on: date
    label: str = Field(min_length=1, max_length=100)


class ClosedPeriodOut(_Out):
    period_id: int
    starts_on: date
    ends_on: date
    label: str


class GenerateIn(_In):
    first: date
    last: date
    dry_run: bool = False


class GeneratedShiftOut(_Out):
    template_id: int
    day: date


class GenerateOut(_Out):
    created: list[GeneratedShiftOut]
    # Already there.
    skipped: list[GeneratedShiftOut]
    # In a closed period.
    blocked: list[GeneratedShiftOut]


def _template(t: Template) -> TemplateBody:
    return TemplateBody(
        template_id=t.template_id,
        venue_id=t.venue_id,
        title=t.title,
        title_en=t.title_en,
        weekday=t.weekday,
        start_time=t.start_time,
        end_time=t.end_time,
        active=t.active,
        places=t.places,
    )


@router.get(
    "/groups/{group_id}/settings",
    response_model=GroupSettingsBody,
    operation_id="getShiftGroupSettings",
    responses=_ERRORS,
)
async def get_settings(actor: Leader, service: Service, group_id: int) -> GroupSettingsBody:
    return GroupSettingsBody.model_validate(await service.get_group_settings(group_id, actor))


@router.put(
    "/groups/{group_id}/settings",
    response_model=GroupSettingsBody,
    operation_id="saveShiftGroupSettings",
    responses=_ERRORS,
)
async def save_settings(
    actor: Leader, service: Service, group_id: int, payload: GroupSettingsBody
) -> GroupSettingsBody:
    saved = await service.save_group_settings(
        GroupSettings(
            group_id, payload.enabled, payload.pool_group_id, payload.training_shifts_needed
        ),
        actor,
    )
    return GroupSettingsBody.model_validate(saved)


@router.get(
    "/groups/{group_id}/templates",
    response_model=list[TemplateBody],
    operation_id="listShiftTemplates",
    responses=_ERRORS,
)
async def list_templates(actor: Leader, service: Service, group_id: int) -> list[TemplateBody]:
    return [_template(t) for t in await service.list_templates(group_id, actor)]


async def _save_template(
    service: ShiftsService, actor: Actor, group_id: int, template_id: int | None, body: TemplateBody
) -> TemplateBody:
    saved = await service.save_template(
        Template(
            template_id,
            group_id,
            body.venue_id,
            body.title,
            body.weekday,
            body.start_time,
            body.end_time,
            body.active,
            list(body.places),
            title_en=body.title_en,
        ),
        actor,
    )
    return _template(saved)


@router.post(
    "/groups/{group_id}/templates",
    status_code=status.HTTP_201_CREATED,
    response_model=TemplateBody,
    operation_id="createShiftTemplate",
    responses=_ERRORS,
)
async def create_template(
    actor: Leader, service: Service, group_id: int, payload: TemplateBody
) -> TemplateBody:
    return await _save_template(service, actor, group_id, None, payload)


@router.put(
    "/groups/{group_id}/templates/{template_id}",
    response_model=TemplateBody,
    operation_id="saveShiftTemplate",
    responses=_ERRORS,
)
async def save_template(
    actor: Leader, service: Service, group_id: int, template_id: int, payload: TemplateBody
) -> TemplateBody:
    """Changes the pattern for shifts generated from now on; shifts already made stay."""
    return await _save_template(service, actor, group_id, template_id, payload)


@router.get(
    "/groups/{group_id}/closed-periods",
    response_model=list[ClosedPeriodOut],
    operation_id="listShiftClosedPeriods",
    responses=_ERRORS,
)
async def list_closed(actor: Leader, service: Service, group_id: int) -> list[ClosedPeriodOut]:
    return [ClosedPeriodOut.model_validate(p) for p in await service.list_closed_periods(group_id, actor)]


@router.post(
    "/groups/{group_id}/closed-periods",
    status_code=status.HTTP_201_CREATED,
    response_model=ClosedPeriodOut,
    operation_id="addShiftClosedPeriod",
    responses=_ERRORS,
)
async def add_closed(
    actor: Leader, service: Service, group_id: int, payload: ClosedPeriodIn
) -> ClosedPeriodOut:
    """No shifts are generated in the period, for example over Christmas."""
    period = await service.add_closed_period(
        group_id, payload.starts_on, payload.ends_on, payload.label, actor
    )
    return ClosedPeriodOut.model_validate(period)


@router.delete(
    "/groups/{group_id}/closed-periods/{period_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeShiftClosedPeriod",
    responses=_ERRORS,
)
async def remove_closed(actor: Leader, service: Service, group_id: int, period_id: int) -> Response:
    await service.remove_closed_period(group_id, period_id, actor)
    return _no_content()


@router.post(
    "/groups/{group_id}/generate",
    response_model=GenerateOut,
    operation_id="generateShifts",
    responses=_ERRORS,
)
async def generate(
    actor: Leader, service: Service, group_id: int, payload: GenerateIn
) -> GenerateOut:
    """Make the dated shifts from the templates, from ``first`` to ``last`` (at most 200 days).
    Running it again makes nothing twice. ``dry_run`` shows what would be made."""
    result = await service.generate_shifts(
        group_id, payload.first, payload.last, actor, dry_run=payload.dry_run
    )

    def rows(pairs: list[tuple[int, date]]) -> list[GeneratedShiftOut]:
        return [GeneratedShiftOut(template_id=t, day=d) for t, d in pairs]

    return GenerateOut(
        created=rows(result.created), skipped=rows(result.skipped), blocked=rows(result.blocked)
    )


# Training


class QualificationIn(_In):
    status: QualificationStatus


class QualificationOut(_Out):
    volunteer_id: int
    group_id: int
    place_kind: PlaceKind
    status: QualificationStatus
    takes_trainees: bool


class TakesTraineesIn(_In):
    takes_trainees: bool


@contextmanager
def _qualification_errors() -> Iterator[None]:
    """The qualifications module has its own errors; they become the same codes."""
    try:
        yield
    except qualification_errors.NotPermittedError as exc:
        raise NotPermittedError(str(exc)) from exc
    except qualification_errors.NotFoundError as exc:
        raise NotFoundError(exc.kind, exc.item_id) from exc
    except qualification_errors.QualificationNotFoundError as exc:
        raise NotFoundError("Qualification", exc.volunteer_id) from exc


def _qualification_actor(actor: Actor) -> QualificationActor:
    assert actor.auth_user_id is not None
    return QualificationActor(auth_user_id=actor.auth_user_id, is_admin=actor.is_admin)


@router.put(
    "/groups/{group_id}/volunteers/{volunteer_id}/qualifications/{place_kind}",
    response_model=QualificationOut,
    operation_id="setShiftQualification",
    responses=_ERRORS,
)
async def set_qualification(
    actor: Leader,
    qualifications: Qualifications,
    group_id: int,
    volunteer_id: int,
    place_kind: PlaceKind,
    payload: QualificationIn,
) -> QualificationOut:
    """Start training (``in_training``) or approve (``approved``). A qualification on a group
    counts in every group below it."""
    with _qualification_errors():
        saved = await qualifications.set_qualification(
            volunteer_id=volunteer_id,
            place_kind=place_kind,
            group_id=group_id,
            status=payload.status,
            actor=_qualification_actor(actor),
        )
    return QualificationOut.model_validate(saved)


@router.delete(
    "/groups/{group_id}/volunteers/{volunteer_id}/qualifications/{place_kind}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeShiftQualification",
    responses=_ERRORS,
)
async def remove_qualification(
    actor: Leader,
    qualifications: Qualifications,
    group_id: int,
    volunteer_id: int,
    place_kind: PlaceKind,
) -> Response:
    """Stop training, or take an approval away."""
    with _qualification_errors():
        await qualifications.remove_qualification(
            volunteer_id=volunteer_id,
            place_kind=place_kind,
            group_id=group_id,
            actor=_qualification_actor(actor),
        )
    return _no_content()


@router.put(
    "/groups/{group_id}/volunteers/{volunteer_id}/qualifications/{place_kind}/takes-trainees",
    response_model=QualificationOut,
    operation_id="setShiftTakesTrainees",
    responses=_ERRORS,
)
async def set_takes_trainees(
    actor: Leader,
    qualifications: Qualifications,
    group_id: int,
    volunteer_id: int,
    place_kind: PlaceKind,
    payload: TakesTraineesIn,
) -> QualificationOut:
    """Whether the volunteer takes training shifts for the place kind, set by a leader for them,
    for example after a talk. The volunteer can change it in the app."""
    with _qualification_errors():
        saved = await qualifications.set_takes_trainees(
            volunteer_id=volunteer_id,
            place_kind=place_kind,
            group_id=group_id,
            takes_trainees=payload.takes_trainees,
            actor=_qualification_actor(actor),
        )
    return QualificationOut.model_validate(saved)
