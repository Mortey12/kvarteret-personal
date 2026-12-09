"""One-off tidy of the hosted Skiftlista demo's Skjenkegruppen, to match the groups proposal.

Hosted demo only (branch skiftlista/demo-hosted). The demo was seeded before the dev seed kept
Skjenkegruppen to board verv, so the synthetic seed's Frivillig, Skiftleder and Gruppeleder are
still there, held by made-up people. This moves those people where the proposal puts them and
removes the three verv:

    Frivillig in Skjenkegruppen    ->  Barista in Stjernesalen
    Skiftleder in Skjenkegruppen   ->  Skiftleder in Stjernesalen
    Gruppeleder in Skjenkegruppen  ->  Leder in Skjenkegruppen

It also puts Skjenkegruppen and every group under it on rabattrinn 3, and removes Skjenkekurs from everyone with a verv in Skjenkegruppen or a group under it:
Skjenkekurs is for people from outside Skjenke who stand in a bar, and the seed gave it to all.

Each row keeps its semester and contract. A row whose person already has the new verv that
semester is dropped instead. Safe to run again: with nothing left to move it changes nothing.
Prints counts only, never names.

    DEV_DATABASE_URL=postgresql+asyncpg://... DEV_SEED_CONFIRM=user@host:port/db \\
    uv run python scripts/dev/demo_tidy_skjenke.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import delete, func, insert, select, update

from app.config import Settings
from app.db.session import build_database_runtime, session_scope
from app.db.tables import assignment_roles, groups, role_assignments
from app.domain.courses.tables import course_completions, courses, group_course_requirements
from app.domain.shifts.tables import shift_templates, shifts
from seed_target import CONFIRM_ENV, SeedRefused, check_database_target, ensure_only_fake_people

DEFAULT_URL = "postgresql+asyncpg://postgres:postgres@localhost:55432/kvarteret_personal_dev"
SKJENKE = "Skjenkegruppen"
# The seed's verv in Skjenkegruppen -> (group, verv) in the groups proposal.
MOVES = {
    "Frivillig": ("Stjernesalen", "Barista"),
    "Skiftleder": ("Stjernesalen", "Skiftleder"),
    "Gruppeleder": (SKJENKE, "Leder"),
}


async def _verv_id(session, group_id: int, name: str) -> int:
    found = await session.scalar(
        select(assignment_roles.c.id).where(
            assignment_roles.c.group_id == group_id, assignment_roles.c.name == name
        )
    )
    if found is not None:
        return found
    return await session.scalar(
        insert(assignment_roles)
        .values(group_id=group_id, name=name, penguin_points=2)
        .returning(assignment_roles.c.id)
    )


async def _skjenke_tree(session, skjenke_id: int) -> set[int]:
    """Skjenkegruppen and every group under it."""
    tree = {skjenke_id}
    while True:
        below = set(
            (
                await session.scalars(
                    select(groups.c.id).where(groups.c.parent_group_id.in_(tree))
                )
            ).all()
        )
        if below <= tree:
            break
        tree |= below
    return tree


async def _drop_skjenkekurs(session, tree: set[int]) -> int:
    """Skjenkekurs off everyone with a verv in Skjenkegruppen or a group under it, and no longer
    required by those groups: it is for people from outside Skjenke who stand in a bar."""
    course_id = await session.scalar(select(courses.c.id).where(courses.c.name == "Skjenkekurs"))
    if course_id is None:
        return 0
    await session.execute(
        delete(group_course_requirements).where(
            group_course_requirements.c.course_id == course_id,
            group_course_requirements.c.group_id.in_(tree),
        )
    )
    members = select(role_assignments.c.volunteer_id).where(role_assignments.c.group_id.in_(tree))
    result = await session.execute(
        delete(course_completions).where(
            course_completions.c.course_id == course_id,
            course_completions.c.volunteer_id.in_(members),
        )
    )
    return result.rowcount or 0


# Halvtimen's shift was seeded as "Åpningsskift"; it is just a shift.
RENAMED = {"Åpningsskift": "Skift"}
# English titles for the seed's shifts, as in seed_shifts.py.
TITLES_EN = {
    "Dagskift": "Day shift",
    "Kveldsskift": "Evening shift",
    "Kjøkken": "Kitchen",
    "Pub": "Pub",
    "Skift": "Shift",
}


async def _shift_titles(session, tree: set[int]) -> int:
    """Renames as in RENAMED and fills in English titles where none is set. The number of
    templates and shifts changed."""
    changed = 0
    for table in (shift_templates, shifts):
        for old, new in RENAMED.items():
            result = await session.execute(
                update(table)
                .where(table.c.group_id.in_(tree), table.c.title == old)
                .values(title=new)
            )
            changed += result.rowcount
        for title, english in TITLES_EN.items():
            result = await session.execute(
                update(table)
                .where(
                    table.c.group_id.in_(tree),
                    table.c.title == title,
                    table.c.title_en.is_(None),
                )
                .values(title_en=english)
            )
            changed += result.rowcount
    return changed


async def tidy(database_url: str) -> dict[str, int]:
    check_database_target(database_url, os.environ.get(CONFIRM_ENV))
    runtime = build_database_runtime(Settings(database_url=database_url, app_env="development"))
    counts = {"flyttet": 0, "dobbel_fjernet": 0, "verv_fjernet": 0, "skjenkekurs_fjernet": 0, "grupper_trinn_3": 0}
    try:
        async with session_scope(runtime) as session:
            await ensure_only_fake_people(session)
            group_ids = dict(
                (await session.execute(select(groups.c.name, groups.c.id))).all()
            )
            skjenke_id = group_ids.get(SKJENKE)
            if skjenke_id is None or "Stjernesalen" not in group_ids:
                raise SystemExit("Fant ikke Skjenkegruppen og Stjernesalen. Ingenting er gjort.")
            for old_name, (group_name, new_name) in MOVES.items():
                old_id = await session.scalar(
                    select(assignment_roles.c.id).where(
                        assignment_roles.c.group_id == skjenke_id,
                        assignment_roles.c.name == old_name,
                    )
                )
                if old_id is None:
                    continue
                target_group = group_ids[group_name]
                target_id = await _verv_id(session, target_group, new_name)
                rows = (
                    await session.execute(
                        select(
                            role_assignments.c.id,
                            role_assignments.c.volunteer_id,
                            role_assignments.c.semester,
                        ).where(role_assignments.c.role_id == old_id)
                    )
                ).all()
                for row_id, volunteer_id, semester in rows:
                    already = await session.scalar(
                        select(func.count()).where(
                            role_assignments.c.volunteer_id == volunteer_id,
                            role_assignments.c.role_id == target_id,
                            role_assignments.c.semester == semester,
                        )
                    )
                    if already:
                        await session.execute(
                            delete(role_assignments).where(role_assignments.c.id == row_id)
                        )
                        counts["dobbel_fjernet"] += 1
                    else:
                        await session.execute(
                            update(role_assignments)
                            .where(role_assignments.c.id == row_id)
                            .values(group_id=target_group, role_id=target_id)
                        )
                        counts["flyttet"] += 1
                await session.execute(delete(assignment_roles).where(assignment_roles.c.id == old_id))
                counts["verv_fjernet"] += 1
            tree = await _skjenke_tree(session, skjenke_id)
            counts["skjenkekurs_fjernet"] = await _drop_skjenkekurs(session, tree)
            await session.execute(
                update(groups).where(groups.c.id.in_(tree)).values(discount_tier=3)
            )
            counts["grupper_trinn_3"] = len(tree)
            counts["skifttitler"] = await _shift_titles(session, tree)
    finally:
        await runtime.aclose()
    return counts


def main() -> None:
    try:
        counts = asyncio.run(tidy(os.environ.get("DEV_DATABASE_URL", DEFAULT_URL)))
    except SeedRefused as refusal:
        raise SystemExit(f"Refused: {refusal}") from None
    print(
        f"Skjenkegruppen ryddet: {counts['flyttet']} rader flyttet, "
        f"{counts['dobbel_fjernet']} doble rader fjernet, {counts['verv_fjernet']} gamle verv fjernet, "
        f"Skjenkekurs fjernet fra {counts['skjenkekurs_fjernet']}, "
        f"{counts['grupper_trinn_3']} grupper på rabattrinn 3, "
        f"{counts['skifttitler']} skift og maler fikk navn rettet eller engelsk tittel."
    )


if __name__ == "__main__":
    main()
