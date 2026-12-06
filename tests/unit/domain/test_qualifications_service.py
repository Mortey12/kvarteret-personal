from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import CheckConstraint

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
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import volunteer_qualifications

SKJENKE = 1
STJERNESALEN = 2
GRONDAHLS = 3


class FakeQualificationsRepository:
    def __init__(self) -> None:
        self.parents: dict[int, int | None] = {
            SKJENKE: None,
            STJERNESALEN: SKJENKE,
            GRONDAHLS: SKJENKE,
        }
        self.volunteers = {10, 11}
        self.admin_groups: dict[UUID, set[int]] = {}
        self.rows: dict[tuple[int, int, PlaceKind], Qualification] = {}
        self.set_by: dict[tuple[int, int, PlaceKind], UUID] = {}

    async def volunteer_exists(self, volunteer_id: int) -> bool:
        return volunteer_id in self.volunteers

    async def group_chain(self, group_id: int) -> list[int]:
        chain: list[int] = []
        current: int | None = group_id
        while current is not None and current in self.parents:
            chain.append(current)
            current = self.parents[current]
        return chain

    async def managed_group_ids(self, auth_user_id: UUID) -> set[int]:
        return self.admin_groups.get(auth_user_id, set())

    async def save_qualification(self, *, volunteer_id, group_id, place_kind, status, set_by):
        key = (volunteer_id, group_id, place_kind)
        existing = self.rows.get(key)
        qualification_id = existing.qualification_id if existing else len(self.rows) + 1
        row = Qualification(qualification_id, volunteer_id, group_id, place_kind, status)
        self.rows[key] = row
        self.set_by[key] = set_by
        return row

    async def delete_qualification(self, *, volunteer_id, group_id, place_kind):
        return self.rows.pop((volunteer_id, group_id, place_kind), None) is not None

    async def set_takes_trainees(
        self, *, volunteer_id, group_id, place_kind, takes_trainees, set_by
    ):
        key = (volunteer_id, group_id, place_kind)
        if key not in self.rows:
            return None
        old = self.rows[key]
        self.rows[key] = Qualification(
            old.qualification_id, volunteer_id, group_id, place_kind, old.status, takes_trainees
        )
        return self.rows[key]

    async def volunteer_qualifications(self, volunteer_id):
        return [q for q in self.rows.values() if q.volunteer_id == volunteer_id]


def _group_admin(repository: FakeQualificationsRepository, *group_ids: int) -> Actor:
    actor = Actor(auth_user_id=uuid4(), is_admin=False)
    repository.admin_groups[actor.auth_user_id] = set(group_ids)
    return actor


async def _set(service, actor, *, group_id=STJERNESALEN, volunteer_id=10, status=QualificationStatus.APPROVED):
    return await service.set_qualification(
        volunteer_id=volunteer_id,
        place_kind=PlaceKind.SKJENKER,
        group_id=group_id,
        status=status,
        actor=actor,
    )


@pytest.mark.asyncio
async def test_admin_sets_a_qualification_in_any_group() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = Actor(auth_user_id=uuid4(), is_admin=True)

    result = await _set(service, actor, group_id=GRONDAHLS)

    assert result.group_id == GRONDAHLS
    assert result.status is QualificationStatus.APPROVED
    assert repository.set_by[(10, GRONDAHLS, PlaceKind.SKJENKER)] == actor.auth_user_id


@pytest.mark.asyncio
async def test_setting_again_changes_the_status_of_the_same_row() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = _group_admin(repository, STJERNESALEN)

    first = await _set(service, actor, status=QualificationStatus.IN_TRAINING)
    second = await _set(service, actor, status=QualificationStatus.APPROVED)

    assert second.qualification_id == first.qualification_id
    assert second.status is QualificationStatus.APPROVED
    assert len(repository.rows) == 1


@pytest.mark.asyncio
async def test_group_admin_of_the_parent_group_manages_its_subgroups() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = _group_admin(repository, SKJENKE)

    result = await _set(service, actor, group_id=STJERNESALEN)

    assert result.group_id == STJERNESALEN


@pytest.mark.asyncio
async def test_group_admin_of_one_bar_may_not_change_another_bar() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = _group_admin(repository, STJERNESALEN)

    with pytest.raises(NotPermittedError):
        await _set(service, actor, group_id=GRONDAHLS)
    assert repository.rows == {}


@pytest.mark.asyncio
async def test_group_admin_of_a_bar_may_not_change_the_parent_group() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = _group_admin(repository, STJERNESALEN)

    with pytest.raises(NotPermittedError):
        await _set(service, actor, group_id=SKJENKE)


@pytest.mark.asyncio
async def test_unknown_group_and_volunteer_are_not_found() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = Actor(auth_user_id=uuid4(), is_admin=True)

    with pytest.raises(NotFoundError) as group_error:
        await _set(service, actor, group_id=99)
    assert group_error.value.kind == "Group"

    with pytest.raises(NotFoundError) as volunteer_error:
        await _set(service, actor, volunteer_id=99)
    assert volunteer_error.value.kind == "Volunteer"


@pytest.mark.asyncio
async def test_remove_deletes_the_row_and_fails_when_there_is_none() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    actor = _group_admin(repository, STJERNESALEN)
    await _set(service, actor)

    await service.remove_qualification(
        volunteer_id=10, place_kind=PlaceKind.SKJENKER, group_id=STJERNESALEN, actor=actor
    )

    assert repository.rows == {}
    with pytest.raises(QualificationNotFoundError) as error:
        await service.remove_qualification(
            volunteer_id=10, place_kind=PlaceKind.SKJENKER, group_id=STJERNESALEN, actor=actor
        )
    assert (error.value.volunteer_id, error.value.group_id, error.value.place_kind) == (
        10,
        STJERNESALEN,
        "skjenker",
    )


@pytest.mark.asyncio
async def test_remove_checks_permission_first() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    await _set(service, Actor(auth_user_id=uuid4(), is_admin=True), group_id=GRONDAHLS)
    actor = _group_admin(repository, STJERNESALEN)

    with pytest.raises(NotPermittedError):
        await service.remove_qualification(
            volunteer_id=10, place_kind=PlaceKind.SKJENKER, group_id=GRONDAHLS, actor=actor
        )
    assert len(repository.rows) == 1


def test_database_checks_match_the_migration() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in volunteer_qualifications.constraints
        if isinstance(constraint, CheckConstraint)
    }

    # The same text as in migrations/versions/20261203_1200_volunteer_qualifications.py.
    assert checks == {
        "volunteer_qualifications_place_kind_valid": (
            "place_kind IN ('skiftleder', 'skjenker', 'kokk')"
        ),
        "volunteer_qualifications_status_valid": "status IN ('in_training', 'approved')",
    }


async def test_a_volunteer_turns_training_off_for_themselves_and_a_leader_may_too() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    admin = Actor(auth_user_id=uuid4(), is_admin=True)
    await service.set_qualification(
        volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=STJERNESALEN,
        status=QualificationStatus.APPROVED, actor=admin,
    )
    saved = await service.set_takes_trainees(
        volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=STJERNESALEN,
        takes_trainees=False, own_volunteer_id=10,
    )
    assert saved.takes_trainees is False
    with pytest.raises(NotPermittedError):
        await service.set_takes_trainees(
            volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=STJERNESALEN,
            takes_trainees=True, own_volunteer_id=11,
        )
    leader = _group_admin(repository, SKJENKE)
    saved = await service.set_takes_trainees(
        volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=STJERNESALEN,
        takes_trainees=True, actor=leader,
    )
    assert saved.takes_trainees is True
    with pytest.raises(QualificationNotFoundError):
        await service.set_takes_trainees(
            volunteer_id=10, place_kind=PlaceKind.KOKK, group_id=STJERNESALEN,
            takes_trainees=False, actor=leader,
        )


async def test_training_is_set_on_the_qualification_that_counts_in_the_bar() -> None:
    repository = FakeQualificationsRepository()
    service = QualificationsService(repository)
    admin = Actor(auth_user_id=uuid4(), is_admin=True)
    await service.set_qualification(
        volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=SKJENKE,
        status=QualificationStatus.APPROVED, actor=admin,
    )
    # Asked from Stjernesalen's board: the row on Skjenkegruppen above it changes.
    saved = await service.set_takes_trainees(
        volunteer_id=10, place_kind=PlaceKind.SKIFTLEDER, group_id=STJERNESALEN,
        takes_trainees=False, actor=admin,
    )
    assert saved.group_id == SKJENKE
    assert repository.rows[(10, SKJENKE, PlaceKind.SKIFTLEDER)].takes_trainees is False
