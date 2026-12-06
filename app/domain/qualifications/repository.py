from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.repository import SqlAlchemyRepository
from app.domain.admin_accounts.tables import group_admin_memberships
from app.domain.groups.tables import groups
from app.domain.qualifications.models import PlaceKind, Qualification, QualificationStatus
from app.domain.qualifications.tables import volunteer_qualifications
from app.domain.volunteers.tables import volunteer_records

# Deeper than any real group tree; stops a broken parent loop.
_MAX_GROUP_DEPTH = 10


class QualificationsRepository(SqlAlchemyRepository):
    async def volunteer_exists(self, volunteer_id: int) -> bool:
        stmt = select(volunteer_records.c.id).where(volunteer_records.c.id == volunteer_id)
        return await self.fetch_scalar(stmt) is not None

    async def group_chain(self, group_id: int) -> list[int]:
        """The group and every group above it, or an empty list when the group does not exist."""
        chain: list[int] = []
        current: int | None = group_id
        while current is not None and current not in chain and len(chain) < _MAX_GROUP_DEPTH:
            row = await self.fetch_first_mapping(
                select(groups.c.id, groups.c.parent_group_id).where(groups.c.id == current)
            )
            if row is None:
                break
            chain.append(row["id"])
            current = row["parent_group_id"]
        return chain

    async def managed_group_ids(self, auth_user_id: UUID) -> set[int]:
        stmt = select(group_admin_memberships.c.group_id).where(
            group_admin_memberships.c.auth_user_id == auth_user_id
        )
        return set(await self.fetch_scalars_all(stmt))

    async def save_qualification(
        self,
        *,
        volunteer_id: int,
        group_id: int,
        place_kind: PlaceKind,
        status: QualificationStatus,
        set_by: UUID,
    ) -> Qualification:
        # One statement that inserts, or updates the row that is there, so two leaders saving
        # the same qualification at the same moment cannot both try to insert it.
        table = volunteer_qualifications
        stmt = (
            insert(table)
            .values(
                volunteer_id=volunteer_id,
                group_id=group_id,
                place_kind=place_kind.value,
                status=status.value,
                set_by=set_by,
            )
            .on_conflict_do_update(
                constraint="volunteer_qualifications_volunteer_group_kind_key",
                set_={"status": status.value, "set_by": set_by, "updated_at": func.now()},
            )
            .returning(table.c.id, table.c.takes_trainees)
        )
        row = await self.fetch_first_mapping(stmt)
        assert row is not None
        return Qualification(
            qualification_id=row["id"],
            volunteer_id=volunteer_id,
            group_id=group_id,
            place_kind=place_kind,
            status=status,
            takes_trainees=row["takes_trainees"],
        )

    async def set_takes_trainees(
        self,
        *,
        volunteer_id: int,
        group_id: int,
        place_kind: PlaceKind,
        takes_trainees: bool,
        set_by: UUID | None,
    ) -> Qualification | None:
        table = volunteer_qualifications
        stmt = (
            update(table)
            .where(
                (table.c.volunteer_id == volunteer_id)
                & (table.c.group_id == group_id)
                & (table.c.place_kind == place_kind.value)
            )
            .values(takes_trainees=takes_trainees, set_by=set_by, updated_at=func.now())
            .returning(table.c.id, table.c.status)
        )
        row = await self.fetch_first_mapping(stmt)
        if row is None:
            return None
        return Qualification(
            qualification_id=row["id"],
            volunteer_id=volunteer_id,
            group_id=group_id,
            place_kind=place_kind,
            status=QualificationStatus(row["status"]),
            takes_trainees=takes_trainees,
        )

    async def volunteer_qualifications(self, volunteer_id: int) -> list[Qualification]:
        table = volunteer_qualifications
        rows = await self.fetch_all_mappings(
            select(table).where(table.c.volunteer_id == volunteer_id).order_by(table.c.id)
        )
        return [
            Qualification(
                qualification_id=r["id"],
                volunteer_id=r["volunteer_id"],
                group_id=r["group_id"],
                place_kind=PlaceKind(r["place_kind"]),
                status=QualificationStatus(r["status"]),
                takes_trainees=r["takes_trainees"],
            )
            for r in rows
        ]

    async def delete_qualification(
        self, *, volunteer_id: int, group_id: int, place_kind: PlaceKind
    ) -> bool:
        table = volunteer_qualifications
        stmt = (
            delete(table)
            .where(
                (table.c.volunteer_id == volunteer_id)
                & (table.c.group_id == group_id)
                & (table.c.place_kind == place_kind.value)
            )
            .returning(table.c.id)
        )
        return await self.fetch_scalar(stmt) is not None
