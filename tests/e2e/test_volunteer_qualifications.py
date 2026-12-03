"""The qualifications repository on migrated PostgreSQL."""

from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import reset_request_session, set_request_session
from app.domain.qualifications.repository import QualificationsRepository
from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from tests.e2e.conftest import requires_e2e_database

pytestmark = requires_e2e_database


async def test_saving_twice_updates_one_row_and_delete_removes_it(e2e_engine, clean_database):
    async with AsyncSession(e2e_engine) as session, session.begin():
        await session.execute(text("""
            INSERT INTO public.groups
                (id, slug, name, is_active, active_through_semester, parent_group_id)
            VALUES (1, 'skjenke', 'Skjenke', true, 20262, NULL),
                   (2, 'stjernesalen', 'Stjernesalen', true, 20262, 1)
        """))
        await session.execute(text("""
            INSERT INTO public.volunteer_records (id, last_name, gender, created_at)
            VALUES (10, 'Test', 'U', now())
        """))
        token = set_request_session(session)
        try:
            repository = QualificationsRepository()
            saved = {
                "volunteer_id": 10,
                "group_id": 2,
                "place_kind": PlaceKind.SKJENKER,
                "set_by": uuid4(),
            }
            first = await repository.save_qualification(
                **saved, status=QualificationStatus.IN_TRAINING
            )
            second = await repository.save_qualification(
                **saved, status=QualificationStatus.APPROVED
            )

            assert second.qualification_id == first.qualification_id
            assert await session.scalar(text(
                "SELECT count(*) FROM public.volunteer_qualifications"
            )) == 1
            assert await session.scalar(text(
                "SELECT status FROM public.volunteer_qualifications"
            )) == "approved"

            assert await repository.group_chain(2) == [2, 1]
            assert await repository.group_chain(99) == []

            removed = {"volunteer_id": 10, "group_id": 2, "place_kind": PlaceKind.SKJENKER}
            assert await repository.delete_qualification(**removed) is True
            assert await repository.delete_qualification(**removed) is False
        finally:
            reset_request_session(token)
