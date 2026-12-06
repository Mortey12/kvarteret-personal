"""Setting and removing qualifications.

An Admin may change qualifications in every group. A Gruppeadmin may change them in a group
they manage and in the groups below it.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.domain.qualifications.errors import (
    NotFoundError,
    NotPermittedError,
    QualificationNotFoundError,
)
from app.domain.qualifications.models import (
    Actor,
    PlaceKind,
    Qualification,
    QualificationStatus,
)


class QualificationsRepositoryProtocol(Protocol):
    async def volunteer_exists(self, volunteer_id: int) -> bool: ...
    async def group_chain(self, group_id: int) -> list[int]: ...
    async def managed_group_ids(self, auth_user_id: UUID) -> set[int]: ...
    async def save_qualification(
        self,
        *,
        volunteer_id: int,
        group_id: int,
        place_kind: PlaceKind,
        status: QualificationStatus,
        set_by: UUID,
    ) -> Qualification: ...
    async def delete_qualification(
        self, *, volunteer_id: int, group_id: int, place_kind: PlaceKind
    ) -> bool: ...
    async def set_takes_trainees(
        self,
        *,
        volunteer_id: int,
        group_id: int,
        place_kind: PlaceKind,
        takes_trainees: bool,
        set_by: UUID | None,
    ) -> Qualification | None: ...
    async def volunteer_qualifications(self, volunteer_id: int) -> list[Qualification]: ...


class QualificationsService:
    def __init__(self, repository: QualificationsRepositoryProtocol) -> None:
        self.repository = repository

    async def set_qualification(
        self,
        *,
        volunteer_id: int,
        place_kind: PlaceKind,
        group_id: int,
        status: QualificationStatus,
        actor: Actor,
    ) -> Qualification:
        """Creates the qualification, or changes the status of the one that exists."""
        await self._check_may_manage(group_id, actor)
        if not await self.repository.volunteer_exists(volunteer_id):
            raise NotFoundError("Volunteer", volunteer_id)
        return await self.repository.save_qualification(
            volunteer_id=volunteer_id,
            group_id=group_id,
            place_kind=place_kind,
            status=status,
            set_by=actor.auth_user_id,
        )

    async def remove_qualification(
        self,
        *,
        volunteer_id: int,
        place_kind: PlaceKind,
        group_id: int,
        actor: Actor,
    ) -> None:
        await self._check_may_manage(group_id, actor)
        removed = await self.repository.delete_qualification(
            volunteer_id=volunteer_id, group_id=group_id, place_kind=place_kind
        )
        if not removed:
            raise QualificationNotFoundError(volunteer_id, group_id, place_kind.value)

    async def set_takes_trainees(
        self,
        *,
        volunteer_id: int,
        place_kind: PlaceKind,
        group_id: int,
        takes_trainees: bool,
        actor: Actor | None = None,
        own_volunteer_id: int | None = None,
    ) -> Qualification:
        """Whether the volunteer takes training shifts for the place kind, on the qualification
        that counts in ``group_id``. The volunteer decides for themselves (``own_volunteer_id``);
        a leader of the group may set it for them."""
        if actor is not None:
            await self._check_may_manage(group_id, actor)
        elif own_volunteer_id != volunteer_id:
            raise NotPermittedError(group_id)
        # The qualification that counts in the group: on the group itself or the nearest group
        # above it, as a qualification on Skjenkegruppen counts in every bar.
        chain = await self.repository.group_chain(group_id)
        rows = {
            q.group_id: q
            for q in await self.repository.volunteer_qualifications(volunteer_id)
            if q.place_kind is place_kind
        }
        target = next((g for g in chain if g in rows), group_id)
        saved = await self.repository.set_takes_trainees(
            volunteer_id=volunteer_id,
            group_id=target,
            place_kind=place_kind,
            takes_trainees=takes_trainees,
            set_by=actor.auth_user_id if actor else None,
        )
        if saved is None:
            raise QualificationNotFoundError(volunteer_id, group_id, place_kind.value)
        return saved

    async def list_own_qualifications(self, volunteer_id: int) -> list[Qualification]:
        """The volunteer's own qualifications, for the app."""
        return await self.repository.volunteer_qualifications(volunteer_id)

    async def _check_may_manage(self, group_id: int, actor: Actor) -> None:
        chain = await self.repository.group_chain(group_id)
        if not chain:
            raise NotFoundError("Group", group_id)
        if actor.is_admin:
            return
        managed = await self.repository.managed_group_ids(actor.auth_user_id)
        if managed.isdisjoint(chain):
            raise NotPermittedError(group_id)
