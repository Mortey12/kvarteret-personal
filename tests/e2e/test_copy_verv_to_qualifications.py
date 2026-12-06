"""The verv copy on migrated PostgreSQL: dry run, apply, and running it again."""

import sys
from pathlib import Path

from sqlalchemy import text

from tests.e2e.conftest import E2E_DATABASE_URL, requires_e2e_database

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "shifts"))

from copy_verv_to_qualifications import copy_verv, target_fingerprint  # noqa: E402

pytestmark = requires_e2e_database


async def _qualifications(engine) -> set[tuple[int, int, str, str]]:
    async with engine.connect() as conn:
        rows = await conn.execute(text(
            "SELECT volunteer_id, group_id, place_kind, status FROM public.volunteer_qualifications"
        ))
        return set(rows.all())


async def test_copy_gives_qualifications_on_the_group_and_runs_twice_safely(
    e2e_engine, clean_database
):
    async with e2e_engine.begin() as conn:
        await conn.execute(text("""
            INSERT INTO public.groups (id, slug, name, is_active, active_through_semester, parent_group_id)
            VALUES (1, 'skjenke', 'Skjenkegruppen', true, 20271, NULL),
                   (2, 'stjernesalen', 'Stjernesalen', true, 20271, 1),
                   (3, 'vakt', 'Vaktetaten', true, 20271, NULL),
                   (4, 'kjokken', 'Kjøkkenet', true, 20271, 1)
        """))
        await conn.execute(text("""
            INSERT INTO public.assignment_roles (id, name, group_id, penguin_points)
            VALUES (1, 'Barista', 2, 1), (2, 'Skiftleder', 2, 1), (3, 'Økonomiansvarlig', 1, 2),
                   (4, 'Vakt', 3, 1), (5, 'Kokk', 4, 1), (6, 'Hjelpsom', 4, 0),
                   (7, 'Pensjonist', 2, 1)
        """))
        await conn.execute(text("""
            INSERT INTO public.volunteer_records (id, last_name, gender, created_at)
            SELECT id, 'Test', 'U', now() FROM generate_series(10, 15) AS id
        """))
        await conn.execute(text("""
            INSERT INTO public.role_assignments (volunteer_id, group_id, role_id, semester, contract_signed)
            VALUES (10, 2, 1, 20262, true), (11, 2, 2, 20262, true), (12, 1, 3, 20262, true),
                   (13, 3, 4, 20262, true), (14, 4, 6, 20262, true), (15, 2, 7, 20262, true)
        """))
        # Already in training as skjenker: left as is.
        await conn.execute(text("""
            INSERT INTO public.volunteer_qualifications (volunteer_id, group_id, place_kind, status)
            VALUES (11, 1, 'skjenker', 'in_training')
        """))

    dry = await copy_verv(E2E_DATABASE_URL, "Skjenkegruppen", apply=False, confirm=None)
    assert "Dry run" in dry
    assert len(await _qualifications(e2e_engine)) == 1

    target = target_fingerprint(E2E_DATABASE_URL)
    await copy_verv(E2E_DATABASE_URL, "Skjenkegruppen", apply=True, confirm=target)
    after = await _qualifications(e2e_engine)
    assert after == {
        (10, 1, "skjenker", "approved"),
        (11, 1, "skjenker", "in_training"),
        (11, 1, "skiftleder", "approved"),
        (14, 1, "kokk", "approved"),  # Hjelpsom in the kitchen
        (15, 1, "skjenker", "approved"),  # Pensjonist in a bar
    }

    again = await copy_verv(E2E_DATABASE_URL, "Skjenkegruppen", apply=True, confirm=target)
    assert "To add: nothing" in again
    assert await _qualifications(e2e_engine) == after
