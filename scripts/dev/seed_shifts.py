"""Synthetic Skiftlista data for the local development database.

Builds on the synthetic seed's Skjenkegruppen: Stjernesalen, Kjøkkenet, Grøndahls and Halvtimen as
subgroups with their verv and made-up members, and Skjenkegruppen itself as in the groups proposal
(board verv only, the ordinary members in the bars), venues (Halvtimen 20+), Brannvernkurs required on
Skjenkegruppen (a leader may override it), qualifications, the bars' weekly templates, and shifts
for ten weeks with Christmas closed from 19 December to 4 January, across the new semester.

- Four weeks back, as weeks that have been worked: every place filled in the end, a few people
  with an extra shift. The last of them was a hard week, where many stepped in.
- A barista in Stjernesalen is a skiftleder in training: three shifts in the history and one in
  the calm week. They hold the skiftleder place, and an approved skiftleder holds the skjenker
  place of the same shift as their trainer, as Skjenke does it.
- This week is hard too: places still to fill, and people off sick on shifts still to come.
- Next week Stjernesalen is fully staffed with nobody on more than one shift, so the board shows
  how a calm week looks. The other bars are partly filled.
- Later weeks are drafts with wishes. A few people have an expired or missing course, one
  Halvtimen member is 19, and there is a week off, a note and an absence, so the warnings show.

Everything Skiftlista owns is written through ``QualificationsService`` and ``ShiftsService``;
only the other modules' fake data (groups, verv, members, courses) and the venues, which have no
service function, are inserted directly.

Deterministic and entirely fake. Does nothing when shift templates already exist.
Run by ``scripts/dev/bootstrap.py``, or directly:

    uv run python scripts/dev/seed_shifts.py
"""

from __future__ import annotations

import asyncio
import os
from collections import Counter
import random
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import delete, insert, select, update

from app.auth.dev_auth import dev_auth_user_id
from app.config import Settings
from app.db.session import build_database_runtime, session_scope
from app.db.tables import (
    assignment_roles,
    course_completions,
    courses,
    group_course_requirements,
    groups,
    role_assignments,
    shift_templates,
    shift_venues,
    volunteer_qualifications,
    volunteer_records,
)
from app.domain.qualifications.models import Actor as QualificationActor
from app.domain.qualifications.repository import QualificationsRepository
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import ShiftsError
from app.domain.shifts.facts import semester_of
from app.domain.shifts.models import Actor, GroupSettings, Template
from app.domain.shifts.repository import ShiftsRepository
from app.domain.shifts.rules import week_start
from app.domain.shifts.service import ShiftsService
from app.domain.shifts.tables import WishAnswer
from app.shared.slugs import slugify
from seed_synthetic import DEV_ADMIN_EMAIL, FIRST_NAMES, LAST_NAMES
from seed_target import CONFIRM_ENV, SeedRefused, check_database_target, ensure_only_fake_people

WEEKS = 10
SKJENKE_TIER = 3
PAST_WEEKS = 4
SL, SK, KOKK = PlaceKind.SKIFTLEDER, PlaceKind.SKJENKER, PlaceKind.KOKK
CALM_BAR = "Stjernesalen"


@dataclass(frozen=True)
class Bar:
    name: str
    # The verv most members have, and the place kind it gives.
    member_verv: str
    place_kind: PlaceKind
    skiftledere: int
    members: int
    in_training: int
    min_age: int | None
    # (title, weekdays, start, end, places)
    templates: tuple[tuple[str, tuple[int, ...], time, time, tuple[PlaceKind, ...]], ...]


# The shifts' titles in English, for those who use Skiftlista in English.
TITLES_EN = {
    "Dagskift": "Day shift",
    "Kveldsskift": "Evening shift",
    "Kjøkken": "Kitchen",
    "Pub": "Pub",
    "Skift": "Shift",
}

# The bars' weeks as they run today. Stjernesalen has enough people for a full week with one
# shift each: 20 places, 10 of them for a skiftleder; on the training shift the trainee holds the
# skiftleder place and their trainer a skjenker place. Tuesday evening is an ordinary
# Kveldsskift; it just has the quiz.
BARS = (
    Bar(
        "Stjernesalen", "Barista", SK, skiftledere=11, members=13, in_training=2, min_age=None,
        templates=(
            ("Dagskift", (0, 1, 2, 3, 4), time(11, 30), time(17), (SL, SK)),
            ("Kveldsskift", (0, 1, 2, 3, 4), time(16, 30), time(22), (SL, SK)),
        ),
    ),
    Bar(
        "Kjøkkenet", "Kokk", KOKK, skiftledere=0, members=7, in_training=1, min_age=None,
        templates=(("Kjøkken", (0, 1, 2, 3, 4), time(14), time(20), (KOKK, KOKK)),),
    ),
    Bar(
        "Grøndahls", "Pubdyr", SK, skiftledere=4, members=6, in_training=1, min_age=None,
        templates=(
            ("Pub", (0, 1, 2, 3), time(19, 30), time(1, 30), (SL, SK)),
            ("Pub", (4, 5), time(20, 30), time(3, 30), (SL, SK)),
        ),
    ),
    Bar(
        "Halvtimen", "Halvtimen-skjenker", SK, skiftledere=3, members=5, in_training=1, min_age=20,
        templates=(("Skift", (4, 5), time(20, 30), time(3, 30), (SL, SK, SK)),),
    ),
)


async def seed_shifts(database_url: str) -> None:
    check_database_target(database_url, os.environ.get(CONFIRM_ENV))
    rng = random.Random(7)
    runtime = build_database_runtime(Settings(database_url=database_url, app_env="development"))
    today = datetime.now(UTC).date()
    first_monday = week_start(today)
    history_start = first_monday - timedelta(days=7 * PAST_WEEKS)
    last_day = first_monday + timedelta(days=7 * WEEKS - 1)
    admin = Actor(auth_user_id=dev_auth_user_id(DEV_ADMIN_EMAIL), is_admin=True)
    try:
        async with session_scope(runtime) as session:
            await ensure_only_fake_people(session)
            if await session.scalar(select(shift_templates.c.id).limit(1)) is not None:
                print("Skiftlista data already seeded; skipping.")
                return
            skjenke_id = await session.scalar(
                select(groups.c.id).where(groups.c.name == "Skjenkegruppen")
            )
            if skjenke_id is None:
                print("No Skjenkegruppen to build on; skipping Skiftlista data.")
                return
            semesters = {semester_of(history_start), semester_of(first_monday), semester_of(last_day)}
            plan = await _insert_structure(session, rng, skjenke_id, semesters, today)
        async with session_scope(runtime) as session:
            await _qualifications(plan, skjenke_id, admin)
            # Training started before the history, so its shifts count ("opplæring 2/3").
            await session.execute(
                update(volunteer_qualifications)
                .where(volunteer_qualifications.c.status == QualificationStatus.IN_TRAINING.value)
                .values(created_at=datetime.combine(history_start, time(0), tzinfo=UTC))
            )
            await _setup(plan, skjenke_id, history_start, last_day, admin)
        async with session_scope(runtime):
            calm_week = await _wishes(rng, plan, first_monday, admin)
        async with session_scope(runtime):
            placed = await _fill(rng, plan, first_monday, calm_week, admin)
        print(
            f"Seeded Skiftlista: {len(BARS)} subgroups of Skjenkegruppen, "
            f"{sum(len(p['people']) for p in plan.values())} members, {WEEKS} weeks of shifts, "
            f"{placed} placements, {PAST_WEEKS} weeks of history; "
            f"{CALM_BAR} fully staffed in the week of {calm_week}."
        )
    finally:
        await runtime.aclose()


async def _insert_structure(session, rng, skjenke_id, semesters, today) -> dict[str, dict]:
    """Subgroups, verv, venues, members and courses: other modules' fake data, inserted directly."""
    now = datetime.now(UTC)
    await _skjenke_board_only(session, skjenke_id)
    # Everyone in Skjenkegruppen, bars and kitchen too, is on rabattrinn 3.
    await session.execute(
        update(groups).where(groups.c.id == skjenke_id).values(discount_tier=SKJENKE_TIER)
    )
    plan: dict[str, dict] = {}
    for bar in BARS:
        group_id = await session.scalar(
            insert(groups)
            .values(
                slug=slugify(bar.name),
                name=bar.name,
                is_active=True,
                active_through_semester=20991,
                parent_group_id=skjenke_id,
                discount_tier=SKJENKE_TIER,
                created_at=now,
            )
            .returning(groups.c.id)
        )
        verv = {}
        for name, points in ((bar.member_verv, 1), ("Skiftleder", 1), (f"Leder av {bar.name}", 2)):
            verv[name] = await session.scalar(
                insert(assignment_roles)
                .values(group_id=group_id, name=name, penguin_points=points)
                .returning(assignment_roles.c.id)
            )
        venue_id = await session.scalar(
            insert(shift_venues).values(name=bar.name, min_age=bar.min_age).returning(shift_venues.c.id)
        )
        people = []
        for index in range(bar.skiftledere + bar.members):
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            # The last Halvtimen member is 19, so the age limit has someone to refuse.
            born = (
                date(today.year - 19, 6, 1)
                if bar.min_age and index == bar.skiftledere + bar.members - 1
                else date(rng.randint(1997, 2005), rng.randint(1, 12), rng.randint(1, 28))
            )
            volunteer_id = await session.scalar(
                insert(volunteer_records)
                .values(
                    first_name=first,
                    last_name=last,
                    email=f"{first}.{last}.{slugify(bar.name)}{index}@example.dev".lower(),
                    birth_date=born,
                    gender=rng.choice(["K", "M"]),
                    created_at=now,
                )
                .returning(volunteer_records.c.id)
            )
            role = (
                f"Leder av {bar.name}"
                if index == 0 and bar.skiftledere
                else "Skiftleder"
                if index < bar.skiftledere
                else bar.member_verv
            )
            for semester in semesters:
                await session.execute(
                    insert(role_assignments).values(
                        volunteer_id=volunteer_id,
                        group_id=group_id,
                        role_id=verv[role],
                        semester=semester,
                        contract_signed=True,
                        created_at=now,
                    )
                )
            people.append(volunteer_id)
        plan[bar.name] = {
            "bar": bar,
            "group_id": group_id,
            "venue_id": venue_id,
            "people": people,
            "skiftledere": people[: bar.skiftledere],
            # The first approved member after the skiftledere trains as skiftleder.
            "skiftleder_trainee": (
                people[bar.skiftledere + bar.in_training] if bar.name == CALM_BAR else None
            ),
        }
    await _courses(session, plan, skjenke_id, semester_of(today), now)
    return plan


async def _skjenke_board_only(session, skjenke_id: int) -> None:
    """Skjenkegruppen as in the groups proposal: its ordinary members sit in the bars, so it keeps
    board verv only. The synthetic seed gives every group Frivillig, Skiftleder and Gruppeleder;
    the first two go with their made-up members, and Gruppeleder becomes Leder."""
    generic = list(
        await session.scalars(
            select(assignment_roles.c.id).where(
                assignment_roles.c.group_id == skjenke_id,
                assignment_roles.c.name.in_(["Frivillig", "Skiftleder"]),
            )
        )
    )
    if generic:
        await session.execute(delete(role_assignments).where(role_assignments.c.role_id.in_(generic)))
        await session.execute(delete(assignment_roles).where(assignment_roles.c.id.in_(generic)))
    await session.execute(
        update(assignment_roles)
        .where(assignment_roles.c.group_id == skjenke_id, assignment_roles.c.name == "Gruppeleder")
        .values(name="Leder")
    )


async def _courses(session, plan, skjenke_id, semester, now) -> None:
    """Brannvernkurs required on Skjenkegruppen; a leader confirms it when placing someone without
    it. Everyone has it except the last member in each group (missing) and the one before
    (expired). Nobody here gets Skjenkekurs: that is for people from outside Skjenke who stand in
    a bar, and these are all in Skjenke."""
    # The base seed makes Skjenkekurs a requirement for all of Skjenkegruppen; members don't need it.
    skjenkekurs = await session.scalar(select(courses.c.id).where(courses.c.name == "Skjenkekurs"))
    if skjenkekurs is not None:
        await session.execute(
            delete(group_course_requirements).where(
                group_course_requirements.c.group_id == skjenke_id,
                group_course_requirements.c.course_id == skjenkekurs,
            )
        )
    brannkurs = await session.scalar(select(courses.c.id).where(courses.c.name == "Brannvernkurs"))
    if brannkurs is not None:
        await session.execute(
            insert(group_course_requirements).values(group_id=skjenke_id, course_id=brannkurs)
        )
    if brannkurs is None:
        return
    expired = semester - 20  # two years ago: four semesters, so no longer valid
    for details in plan.values():
        people = details["people"]
        for volunteer_id in people[:-1]:
            await session.execute(
                insert(course_completions).values(
                    volunteer_id=volunteer_id,
                    course_id=brannkurs,
                    completed_semester=expired if volunteer_id == people[-2] else semester,
                    created_at=now,
                )
            )


async def _qualifications(plan, skjenke_id, admin: Actor) -> None:
    """Skjenker on Skjenkegruppen counts in every bar; skiftleder and kokk on the own group."""
    service = QualificationsService(QualificationsRepository())
    actor = QualificationActor(auth_user_id=admin.auth_user_id, is_admin=True)
    for details in plan.values():
        bar: Bar = details["bar"]
        members = details["people"][bar.skiftledere :]
        for volunteer_id in details["people"]:
            in_training = volunteer_id in members[: bar.in_training]
            await service.set_qualification(
                volunteer_id=volunteer_id,
                place_kind=bar.place_kind,
                group_id=skjenke_id if bar.place_kind is SK else details["group_id"],
                status=QualificationStatus.IN_TRAINING if in_training else QualificationStatus.APPROVED,
                actor=actor,
            )
        for volunteer_id in details["skiftledere"]:
            await service.set_qualification(
                volunteer_id=volunteer_id,
                place_kind=SL,
                group_id=details["group_id"],
                status=QualificationStatus.APPROVED,
                actor=actor,
            )
        if details["skiftleder_trainee"] is not None:
            await service.set_qualification(
                volunteer_id=details["skiftleder_trainee"],
                place_kind=SL,
                group_id=details["group_id"],
                status=QualificationStatus.IN_TRAINING,
                actor=actor,
            )


async def _setup(plan, skjenke_id, first_monday, last_day, admin: Actor) -> None:
    service = ShiftsService(ShiftsRepository())
    christmas_year = first_monday.year if first_monday.month >= 7 else first_monday.year - 1
    for details in plan.values():
        bar: Bar = details["bar"]
        group_id = details["group_id"]
        await service.save_group_settings(GroupSettings(group_id, True, skjenke_id, 3), admin)
        for title, weekdays, start, end, places in bar.templates:
            for weekday in weekdays:
                await service.save_template(
                    Template(
                        None, group_id, details["venue_id"], title, weekday, start, end, True,
                        list(places), title_en=TITLES_EN.get(title),
                    ),
                    admin,
                )
        await service.add_closed_period(
            group_id, date(christmas_year, 12, 19), date(christmas_year + 1, 1, 4), "Juleferie", admin
        )
        await service.generate_shifts(group_id, first_monday, last_day, admin)


async def _wishes(rng, plan, first_monday, admin: Actor) -> date:
    """Members answer for their group's coming shifts; some have not answered yet. Returns the
    calm week: the first week after this one with shifts in Stjernesalen, where everyone there
    answers want or can, as people do when they have cleared their week."""
    service = ShiftsService(ShiftsRepository())
    now = datetime.now(UTC)
    calm_week = None
    for details in plan.values():
        weeks = {}
        for weeks_ahead in range(WEEKS):
            monday = first_monday + timedelta(days=7 * weeks_ahead)
            week = await service.get_week(details["group_id"], monday, admin)
            weeks[monday] = [s.shift_id for s in week.shifts if s.starts_at > now]
        if details["bar"].name == CALM_BAR:
            calm_week = next(m for m, ids in weeks.items() if m > first_monday and ids)
        for volunteer_id in details["people"]:
            if rng.random() < 0.15:
                continue  # has not answered yet
            answers = []
            for monday, shift_ids in weeks.items():
                calm = monday == calm_week and details["bar"].name == CALM_BAR
                weights = (5, 5, 0) if calm else (4, 3, 3)
                answers += [(s, rng.choices(list(WishAnswer), weights=weights)[0]) for s in shift_ids]
            await service.set_wishes(volunteer_id, answers, Actor(None, volunteer_id=volunteer_id))
    return calm_week


async def _fill(rng, plan, first_monday, calm_week, admin: Actor) -> int:
    """Places filled by a leader, and every week published.

    - The past weeks are worked weeks: every place filled, mostly one shift each. Last week was
      hard: a third of the people could not work, so the rest stepped in with extra shifts.
    - This week is partly filled, and next week Stjernesalen is fully staffed with one shift
      each while the other groups are partly filled.
    """
    service = ShiftsService(ShiftsRepository())
    last_week = first_monday - timedelta(days=7)
    weeks = [first_monday - timedelta(days=7 * n) for n in range(PAST_WEEKS, 0, -1)]
    weeks += [first_monday, calm_week]
    placed = 0
    for details in plan.values():
        calm_bar = details["bar"].name == CALM_BAR
        for monday in weeks:
            past = monday < first_monday
            one_each = calm_bar and monday == calm_week
            full = past or one_each
            people = details["people"]
            away = set(rng.sample(people, len(people) // 3)) if monday == last_week else set()
            week = await service.get_week(details["group_id"], monday, admin)
            pool = await service.get_pool(details["group_id"], monday, admin)
            answers = {m.volunteer_id: m.wishes for m in pool}
            shifts_this_week: Counter[int] = Counter()
            for shift in week.shifts:
                trainer_needed = False
                for place in shift.places:
                    trainee = details["skiftleder_trainee"]
                    if trainer_needed and place.place_kind is not SL:
                        # The trainee's trainer: an approved skiftleder on an ordinary place.
                        candidates = [v for v in details["skiftledere"] if v != trainee]
                        for volunteer_id in sorted(candidates, key=lambda v: shifts_this_week[v]):
                            if one_each and shifts_this_week[volunteer_id]:
                                continue
                            try:
                                await service.place_volunteer(place.place_id, volunteer_id, admin)
                            except ShiftsError:
                                continue
                            shifts_this_week[volunteer_id] += 1
                            placed += 1
                            trainer_needed = False
                            break
                        continue
                    if not full and place.place_kind is not SL and rng.random() < 0.25:
                        continue  # still to fill
                    candidates = details["skiftledere"] if place.place_kind is SL else people
                    training_shift = (
                        trainee is not None
                        and (one_each or (past and monday != last_week))
                        and place.place_kind is SL
                        and not shifts_this_week[trainee]
                    )
                    if training_shift:
                        candidates = [trainee]  # one skiftleder shift in training a week
                    candidates = [v for v in candidates if v not in away] or candidates
                    # Fewest shifts this week first; a skiftleder only on a skjenker place when no
                    # one else can, so the skiftleder places that only they can take stay coverable.
                    spare = set(details["skiftledere"]) if place.place_kind is not SL else set()
                    ordered = sorted(
                        rng.sample(candidates, len(candidates)),
                        key=lambda v: (
                            shifts_this_week[v],
                            v in spare,
                            _rank(answers.get(v, {}).get(shift.shift_id)),
                        ),
                    )
                    for volunteer_id in ordered:
                        if one_each and shifts_this_week[volunteer_id]:
                            break
                        if answers.get(volunteer_id, {}).get(shift.shift_id) is WishAnswer.CANNOT:
                            continue
                        try:
                            await service.place_volunteer(place.place_id, volunteer_id, admin)
                        except ShiftsError:
                            continue
                        shifts_this_week[volunteer_id] += 1
                        placed += 1
                        trainer_needed = training_shift
                        break
            await service.publish_week(details["group_id"], monday, admin)
    await _marks(rng, plan, first_monday, calm_week, admin, service)
    return placed


def _rank(answer: WishAnswer | None) -> int:
    return {WishAnswer.WANT: 0, WishAnswer.CAN: 1, None: 2}.get(answer, 3)


async def _marks(rng, plan, first_monday, calm_week, admin: Actor, service: ShiftsService) -> None:
    """People off sick on this week's coming shifts, plus a week off and a note later on."""
    now = datetime.now(UTC)
    for details in plan.values():
        week = await service.get_week(details["group_id"], first_monday, admin)
        coming = [
            placement
            for shift in week.shifts
            if shift.starts_at > now
            for place in shift.places
            for placement in place.placements
        ]
        for placement in rng.sample(coming, min(len(coming), 2)):
            await service.report_absence(
                placement.placement_id, Actor(None, volunteer_id=placement.volunteer_id), "Syk"
            )
    later = calm_week + timedelta(days=7)
    stjernesalen = plan[CALM_BAR]["people"]
    await service.set_week_off(stjernesalen[-3], later, True, admin)
    await service.set_week_note(stjernesalen[-4], later, "Eksamen torsdag", admin)


if __name__ == "__main__":
    url = os.environ.get(
        "DEV_DATABASE_URL",
        "postgresql+asyncpg://postgres:postgres@localhost:55432/kvarteret_personal_dev",
    )
    try:
        asyncio.run(seed_shifts(url))
    except SeedRefused as refusal:
        raise SystemExit(f"Refused: {refusal}") from None
