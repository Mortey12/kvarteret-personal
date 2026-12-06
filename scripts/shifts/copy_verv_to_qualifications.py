"""One-off copy of verv into qualifications, so Skiftlista starts with the people a group has.

It reads the verv held in a group and the groups below it (Skjenkegruppen and its bars), in every
semester, and gives each person the qualifications their verv imply, on that group, so they count
in every bar below it. Qualifications are written through ``QualificationsService``.

- Dry run by default: nothing is written; it prints counts per verv and the verv it does not
  recognise. No names are printed.
- ``--apply`` writes, and only when ``COPY_CONFIRM`` equals the whole target, written
  ``user@host:port/database`` (no password), which the dry run prints.
- Nothing that exists is changed: someone already qualified for a place kind is left as they are,
  so running it again adds nothing.

    uv run python scripts/shifts/copy_verv_to_qualifications.py --group Skjenkegruppen
    COPY_CONFIRM=<target> uv run python scripts/shifts/copy_verv_to_qualifications.py \\
        --group Skjenkegruppen --apply
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.config import Settings
from app.db.session import build_database_runtime, session_scope
from app.domain.groups.tables import groups
from app.domain.qualifications.models import Actor
from app.domain.qualifications.repository import QualificationsRepository
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import PlaceKind, QualificationStatus, volunteer_qualifications
from app.domain.role_assignments.tables import assignment_roles, role_assignments

CONFIRM_ENV = "COPY_CONFIRM"
SK, SL, KOKK = PlaceKind.SKJENKER, PlaceKind.SKIFTLEDER, PlaceKind.KOKK

# Which place kinds a verv gives. Names are compared without case and surrounding spaces. A verv
# that is not here gives nothing and is listed in the report, so a missing name is noticed.
VERV_PLACE_KINDS: dict[str, frozenset[PlaceKind]] = {
    "barista": frozenset({SK}),
    "pubdyr": frozenset({SK}),
    "halvtimen-skjenker": frozenset({SK}),
    "skjenker": frozenset({SK}),
    "skiftleder": frozenset({SL, SK}),
    "leder av stjernesalen": frozenset({SL, SK}),
    "leder av grøndahls": frozenset({SL, SK}),
    "leder av halvtimen": frozenset({SL, SK}),
    "kokk": frozenset({KOKK}),
    "kokkeleder": frozenset({KOKK}),
}

# Verv every subgroup has, which give what that subgroup does: kokk in the kitchen, skjenker in a
# bar. A group is a kitchen when it has a kitchen verv, so no group name is written here.
SUBGROUP_VERV = frozenset({"pensjonist", "hjelpsom"})
KITCHEN_VERV = frozenset({"kokk", "kokkeleder"})


class CopyRefused(Exception):
    """The run was refused before anything was written."""


@dataclass(frozen=True, slots=True)
class Verv:
    volunteer_id: int
    name: str | None
    group_id: int | None = None


@dataclass(slots=True)
class Plan:
    # (volunteer id, place kind) to give, sorted.
    to_add: list[tuple[int, PlaceKind]] = field(default_factory=list)
    already: int = 0
    # Verv name -> people holding it, for the report.
    by_verv: Counter[str] = field(default_factory=Counter)
    unrecognised: Counter[str] = field(default_factory=Counter)


def verv_key(name: str | None) -> str:
    return (name or "").strip().casefold()


def plan_copy(
    verv: Iterable[Verv],
    existing: set[tuple[int, PlaceKind]],
    *,
    kitchen_groups: frozenset[int] = frozenset(),
    mapping: Mapping[str, frozenset[PlaceKind]] = VERV_PLACE_KINDS,
) -> Plan:
    """What to add: one qualification per person and place kind their verv give, except those
    they already have. Pensjonist and Hjelpsom give kokk in a kitchen group and skjenker
    elsewhere. Pure: no database."""
    plan = Plan()
    wanted: set[tuple[int, PlaceKind]] = set()
    seen: set[tuple[int, str]] = set()
    for row in verv:
        key = verv_key(row.name)
        label = row.name.strip() if row.name and row.name.strip() else "(no verv)"
        if key in SUBGROUP_VERV:
            in_kitchen = row.group_id in kitchen_groups
            kinds = frozenset({KOKK if in_kitchen else SK})
            if in_kitchen:
                key, label = f"{key} (kitchen)", f"{label} (kitchen)"
        else:
            kinds = mapping.get(key)
        if (row.volunteer_id, key) in seen:
            continue
        seen.add((row.volunteer_id, key))
        if kinds is None:
            plan.unrecognised[label] += 1
            continue
        plan.by_verv[label] += 1
        wanted |= {(row.volunteer_id, kind) for kind in kinds}
    plan.already = len(wanted & existing)
    plan.to_add = sorted(wanted - existing, key=lambda pair: (pair[0], pair[1].value))
    return plan


def target_fingerprint(database_url: str) -> str:
    """``user@host:port/database`` of a URL, without the password."""
    url = make_url(database_url)
    port = f":{url.port}" if url.port else ""
    return f"{url.username or ''}@{url.host or ''}{port}/{url.database or ''}"


def check_apply(database_url: str, confirm: str | None) -> None:
    expected = target_fingerprint(database_url)
    if confirm != expected:
        raise CopyRefused(f"To write, set {CONFIRM_ENV}={expected}.")


def format_report(plan: Plan, group_name: str, target: str, applied: bool) -> str:
    lines = [f"Copy of verv to qualifications in {group_name} ({target})", ""]
    lines.append("People per verv that gives qualifications:")
    lines += [f"  {name}: {count}" for name, count in sorted(plan.by_verv.items())] or ["  none"]
    lines.append("Verv that give nothing (check that none is missing from the mapping):")
    lines += [f"  {name}: {count}" for name, count in sorted(plan.unrecognised.items())] or ["  none"]
    per_kind = Counter(kind.value for _, kind in plan.to_add)
    lines.append(f"Already qualified, left as they are: {plan.already}")
    lines.append(
        "To add: "
        + (", ".join(f"{kind} {count}" for kind, count in sorted(per_kind.items())) or "nothing")
    )
    lines.append("")
    lines.append("Written." if applied else "Dry run: nothing was written. Add --apply to write.")
    return "\n".join(lines)


async def _group(session, name: str) -> tuple[int, set[int]]:
    """The group and every group below it."""
    rows = (await session.execute(select(groups.c.id, groups.c.parent_group_id, groups.c.name))).all()
    found = [row.id for row in rows if row.name == name]
    if len(found) != 1:
        raise CopyRefused(f"Expected one group named {name!r}, found {len(found)}.")
    tree = {row.id: row.parent_group_id for row in rows}
    below = {found[0]}
    changed = True
    while changed:
        changed = False
        for group_id, parent in tree.items():
            if parent in below and group_id not in below:
                below.add(group_id)
                changed = True
    return found[0], below


async def copy_verv(
    database_url: str, group_name: str, *, apply: bool, confirm: str | None
) -> str:
    if apply:
        check_apply(database_url, confirm)
    runtime = build_database_runtime(Settings(database_url=database_url))
    try:
        async with session_scope(runtime) as session:
            group_id, below = await _group(session, group_name)
            kitchen_groups = frozenset(
                row.group_id
                for row in (
                    await session.execute(
                        select(assignment_roles.c.group_id, assignment_roles.c.name).where(
                            assignment_roles.c.group_id.in_(below)
                        )
                    )
                ).all()
                if verv_key(row.name) in KITCHEN_VERV
            )
            verv = [
                Verv(row.volunteer_id, row.name, row.group_id)
                for row in (
                    await session.execute(
                        select(
                            role_assignments.c.volunteer_id,
                            assignment_roles.c.name,
                            role_assignments.c.group_id,
                        )
                        .select_from(
                            role_assignments.outerjoin(
                                assignment_roles, assignment_roles.c.id == role_assignments.c.role_id
                            )
                        )
                        .where(role_assignments.c.group_id.in_(below))
                    )
                ).all()
            ]
            q = volunteer_qualifications
            existing = {
                (row.volunteer_id, PlaceKind(row.place_kind))
                for row in (
                    await session.execute(
                        select(q.c.volunteer_id, q.c.place_kind).where(q.c.group_id == group_id)
                    )
                ).all()
            }
            plan = plan_copy(verv, existing, kitchen_groups=kitchen_groups)
            if apply:
                service = QualificationsService(QualificationsRepository())
                actor = Actor(auth_user_id=None, is_admin=True)
                for volunteer_id, place_kind in plan.to_add:
                    await service.set_qualification(
                        volunteer_id=volunteer_id,
                        place_kind=place_kind,
                        group_id=group_id,
                        status=QualificationStatus.APPROVED,
                        actor=actor,
                    )
        return format_report(plan, group_name, target_fingerprint(database_url), apply)
    finally:
        await runtime.aclose()


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="One-off copy of verv into qualifications.")
    parser.add_argument("--group", default="Skjenkegruppen", help="the group to copy for")
    parser.add_argument("--apply", action="store_true", help="write; needs COPY_CONFIRM")
    args = parser.parse_args(argv)
    database_url = env.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is required.", file=sys.stderr)
        return 2
    try:
        print(
            asyncio.run(
                copy_verv(database_url, args.group, apply=args.apply, confirm=env.get(CONFIRM_ENV))
            )
        )
    except CopyRefused as refusal:
        print(f"Refused: {refusal}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
