"""Testers for the hosted Skiftlista demo, read from an Excel file.

Hosted demo only (branch skiftlista/demo-hosted, never for Kvarteret's real deployment). Each row
of the sheet is one tester; the columns, in any order, with a header row:

    Navn   the full name, as it shows on the board ("Kari Nordmann")
    Verv   the board verv the tester holds, as in the groups proposal (see BOARD_VERV); empty
           means none
    Bar    Stjernesalen, Kjøkkenet, Grøndahls or Halvtimen: where the tester works shifts; empty
           means the bar of a bar's own board verv; for a board verv in Skjenkegruppen, on the
           board only (no bar: Rolle and the columns below give qualifications only, and
           they answer wishes and ask in every bar where qualified); else Stjernesalen
    Rolle  skiftleder, skjenker or kokk (kokk only in Kjøkkenet); empty means kokk in Kjøkkenet,
           else skjenker
    Kokk   ja / nei: also a kokk in Kjøkkenet, by qualification only (no verv there, so their
           own group stays the bar; the kitchen leader places them, or they ask for a shift)
    Skjenker  ja / nei: the same the other way, for a kokk in Kjøkkenet: also a skjenker in every
           bar, by qualification only, so the kitchen stays their group
    Skiftleder  ja / nei: for a kokk in Kjøkkenet: also a skiftleder (and skjenker) in every
           bar, by qualification only. In a bar, write skiftleder in Rolle instead
    Leder  ja / nei: a leader also logs in to the leader page (Admin in the demo)

A tester becomes a volunteer with an @example.dev email made from the name, valid Brannvernkurs
(no Skjenkekurs: that is for people from outside Skjenke), and an approved qualification (a skiftleder is also an approved skjenker). Their
verv, this semester and the next, follow the groups proposal under review:
- A board verv sits in Skjenkegruppen, or in the bar for a bar's own board verv. Those also get
  "Styremedlem Skjenke" in Skjenkegruppen.
- The bar's own verv (Skiftleder, or the member verv such as Barista) makes the bar their own,
  so they take and answer shifts there. A tester whose board verv already sits in the bar gets
  no second verv there.
A verv the demo does not have yet is made. A leader also gets a user account for /login/demo.

Running it again adds the new rows, and makes Leder match the sheet for testers already there:
ja gives them a leader account (or makes theirs Admin again), nei makes theirs Frivillig. The
demo lets nobody change access in Admin-kontoer, so the sheet is where that happens. It also
makes an existing tester's verv in Skjenkegruppen and its bars match Verv, Bar and Rolle, this
semester and the next, since the demo lets nobody remove a verv by hand, and adds the
qualifications Rolle, Kokk, Skiftleder and Skjenker give. Qualifications the sheet does not give
are left; their rows are printed by number, to remove on the leader page if wrong.

The names stay on this machine and in the demo database: the script prints counts and row numbers
only, and writes who logs in with which email next to the sheet, as "<sheet>-innlogging.xlsx".

    DEV_DATABASE_URL=postgresql+asyncpg://... DEV_SEED_CONFIRM=user@host:port/db \\
    DEV_ADMIN_EMAIL=demo.leder@example.dev \\
    uv run --with openpyxl python scripts/dev/demo_testers.py /mnt/c/Users/<deg>/Downloads/testere.xlsx

The same checks as the seed run first: a database off this machine needs DEV_SEED_CONFIRM, and
nothing is written while anyone in the database has an email outside @example.dev.
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from openpyxl import Workbook, load_workbook
from sqlalchemy import and_, delete, insert, select, update

from app.auth.dev_auth import dev_auth_user_id
from app.auth.roles import UserRole
from app.config import Settings
from app.db.session import build_database_runtime, session_scope
from app.db.tables import (
    assignment_roles,
    course_completions,
    courses,
    groups,
    role_assignments,
    user_accounts,
    volunteer_records,
)
from app.domain.qualifications.models import Actor
from app.domain.qualifications.repository import QualificationsRepository
from app.domain.qualifications.service import QualificationsService
from app.domain.qualifications.tables import (
    PlaceKind,
    QualificationStatus,
    volunteer_qualifications,
)
from app.domain.shifts.facts import semester_of
from app.shared.slugs import slugify
from seed_target import (
    CONFIRM_ENV,
    SeedRefused,
    check_database_target,
    ensure_only_fake_people,
)

DEFAULT_URL = (
    "postgresql+asyncpg://postgres:postgres@localhost:55432/kvarteret_personal_dev"
)
FAKE_DOMAIN = "@example.dev"
DEFAULT_BAR = "Stjernesalen"
# The verv a bar's ordinary members have, as in seed_shifts.py.
MEMBER_VERV = {
    "Stjernesalen": "Barista",
    "Kjøkkenet": "Kokk",
    "Grøndahls": "Pubdyr",
    "Halvtimen": "Halvtimen-skjenker",
}
SKJENKE = "Skjenkegruppen"
# The board verv in the groups proposal (awaiting review), and the group each sits in. None means
# the bar in the row's Bar column (for Personalansvarlig, one of PERSONNEL_BARS).
BOARD_VERV: dict[str, str | None] = {
    "Leder": SKJENKE,
    "Nestleder": SKJENKE,
    "Økonomiansvarlig": SKJENKE,
    "Rekrutteringsansvarlig": SKJENKE,
    "Sosialansvarlig": SKJENKE,
    "Innkjøpsansvarlig": SKJENKE,
    # Vara is on the board but counts as an ordinary member: their only verv, in Skjenkegruppen,
    # worth what a member verv is worth. Like a board verv with Bar empty, they have no bar of
    # their own; Bar, if written, is ignored.
    "Vara": SKJENKE,
    "Leder av Stjernesalen": "Stjernesalen",
    "Leder av Grøndahls": "Grøndahls",
    "Leder av Halvtimen": "Halvtimen",
    "Kokkeleder": "Kjøkkenet",
    "Personalansvarlig": None,
}
PERSONNEL_BARS = ("Stjernesalen", "Grøndahls")
# For those whose board verv sits in a bar or the kitchen.
BOARD_MEMBER_VERV = "Styremedlem Skjenke"
# Penguin points for verv the script makes; any other board verv is worth 2.
VERV_POINTS = {BOARD_MEMBER_VERV: 0, "Vara": 1}
ROLES = {
    "skiftleder": PlaceKind.SKIFTLEDER,
    "skjenker": PlaceKind.SKJENKER,
    "kokk": PlaceKind.KOKK,
}
YES = {"ja", "j", "yes", "y", "x", "1", "true"}
NO = {"", "nei", "n", "no", "0", "false"}
# The roles that log in to the leader page (see the demo branch in /login/app).
LEADER_ROLES = {UserRole.ADMIN.value, UserRole.GROUP_ADMIN.value}


class SheetError(ValueError):
    """The sheet cannot be read; says which row, never whose."""


@dataclass(frozen=True)
class TesterRow:
    row: int
    first_name: str
    last_name: str
    # None: on the board only, with no bar of their own (a board verv in Skjenkegruppen, Bar empty).
    bar: str | None
    role: PlaceKind
    leader: bool
    verv: str | None = None
    # Also a kokk in Kjøkkenet, by qualification only: no verv there, so their group stays the bar.
    cook: bool = False
    # A kokk in Kjøkkenet also a skjenker in the bars, by qualification only.
    pours: bool = False
    # A kokk in Kjøkkenet also a skiftleder in the bars, by qualification only.
    leads: bool = False

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def board_group(self) -> str | None:
        """The group the board verv sits in."""
        if self.verv is None:
            return None
        return BOARD_VERV[self.verv] or self.bar

    def verv_list(self) -> list[tuple[str, str]]:
        """(group, verv) for each verv the tester holds."""
        held: list[tuple[str, str]] = []
        if self.bar is not None and self.board_group != self.bar:
            work = (
                "Skiftleder"
                if self.role is PlaceKind.SKIFTLEDER
                else MEMBER_VERV[self.bar]
            )
            held.append((self.bar, work))
        if self.verv is not None and self.board_group is not None:
            held.append((self.board_group, self.verv))
            if self.board_group != SKJENKE:
                held.append((SKJENKE, BOARD_MEMBER_VERV))
        return held


@dataclass(frozen=True)
class Run:
    # (tester, email, added) per row.
    results: list[tuple[TesterRow, str, bool]]
    leader_changes: int
    # Rows of existing testers whose verv or qualifications differ from the sheet.
    differing_rows: list[int]
    # Existing testers whose verv were made to match the sheet.
    verv_fixed: int = 0
    # Leader accounts newly linked to their volunteer profile.
    linked: int = 0


def leader_change(wanted: bool, role: str | None) -> UserRole | None:
    """The role that makes a tester's account match Leder in the sheet, or None if it does.

    role is the account's role now, None when the tester has no account.
    """
    is_leader = role in LEADER_ROLES
    if wanted and not is_leader:
        return UserRole.ADMIN
    if not wanted and is_leader:
        return UserRole.VOLUNTEER
    return None


def qualification_kinds(
    tester: TesterRow, skjenke_id: int, bar_ids: dict[str, int]
) -> list[tuple[PlaceKind, int]]:
    """(place kind, group) for each approved qualification the tester gets."""
    if tester.bar is None:
        # On the board only: Rolle and the columns say what they are qualified for, with no verv
        # in a bar. Skjenker and skiftleder on Skjenkegruppen count in every bar under it.
        kinds = []
        if tester.role is PlaceKind.KOKK or tester.cook:
            kinds.append((PlaceKind.KOKK, bar_ids["Kjøkkenet"]))
        if tester.role is not PlaceKind.KOKK or tester.pours or tester.leads:
            kinds.append((PlaceKind.SKJENKER, skjenke_id))
        if tester.role is PlaceKind.SKIFTLEDER or tester.leads:
            kinds.append((PlaceKind.SKIFTLEDER, skjenke_id))
        return kinds
    if tester.role is PlaceKind.KOKK:
        kinds = [(PlaceKind.KOKK, bar_ids[tester.bar])]
        # On Skjenkegruppen, so they count in every bar under it. A skiftleder is a skjenker too.
        if tester.pours or tester.leads:
            kinds.append((PlaceKind.SKJENKER, skjenke_id))
        if tester.leads:
            kinds.append((PlaceKind.SKIFTLEDER, skjenke_id))
        return kinds
    # A skjenker qualification on Skjenkegruppen counts in every bar under it.
    kinds = [(PlaceKind.SKJENKER, skjenke_id)]
    if tester.role is PlaceKind.SKIFTLEDER:
        kinds.append((PlaceKind.SKIFTLEDER, bar_ids[tester.bar]))
    if tester.cook:
        kinds.append((PlaceKind.KOKK, bar_ids["Kjøkkenet"]))
    return kinds


def _cell(value: object) -> str:
    return "" if value is None else str(value).strip()


def read_testers(path: Path) -> list[TesterRow]:
    """The testers in the first sheet. Raises SheetError naming the row, not the person."""
    sheet = load_workbook(path, read_only=True, data_only=True).worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [_cell(v).lower() for v in next(rows, ())]
    if "navn" not in header:
        raise SheetError("Fant ingen kolonne «Navn» i første rad.")
    column = {
        name: header.index(name)
        for name in (
            "navn",
            "verv",
            "bar",
            "rolle",
            "kokk",
            "skiftleder",
            "skjenker",
            "leder",
        )
        if name in header
    }
    bars = {slugify(bar): bar for bar in MEMBER_VERV}
    board_verv = {slugify(verv): verv for verv in BOARD_VERV}

    def get(values: tuple, name: str) -> str:
        index = column.get(name)
        return _cell(values[index]) if index is not None and index < len(values) else ""

    testers = []
    for number, values in enumerate(rows, start=2):
        full_name = " ".join(get(values, "navn").split())
        if not full_name:
            continue
        parts = full_name.split(" ")
        if len(parts) < 2:
            raise SheetError(f"Rad {number}: skriv både fornavn og etternavn.")
        verv = None
        if get(values, "verv"):
            verv = board_verv.get(slugify(get(values, "verv")))
            if verv is None:
                raise SheetError(
                    f"Rad {number}: ukjent verv. Bruk et av: {', '.join(BOARD_VERV)}."
                )
        verv_bar = BOARD_VERV[verv] if verv is not None else None
        bar: str | None
        if verv_bar == SKJENKE and (not get(values, "bar") or verv == "Vara"):
            # A board verv in Skjenkegruppen and no bar: on the board only.
            bar = None
        else:
            if verv_bar == SKJENKE:
                verv_bar = None
            bar = bars.get(slugify(get(values, "bar") or verv_bar or DEFAULT_BAR))
            if bar is None:
                raise SheetError(
                    f"Rad {number}: ukjent bar. Bruk {', '.join(MEMBER_VERV)}."
                )
            if verv_bar is not None and bar != verv_bar:
                raise SheetError(
                    f"Rad {number}: {verv} hører til {verv_bar}, så Bar må være {verv_bar}."
                )
            if (
                verv == "Personalansvarlig"
                and bar not in PERSONNEL_BARS
            ):
                raise SheetError(
                    f"Rad {number}: {verv} finnes bare i {' og '.join(PERSONNEL_BARS)}."
                )
        default_role = "kokk" if bar == "Kjøkkenet" else "skjenker"
        role = ROLES.get(get(values, "rolle").lower() or default_role)
        if role is None:
            raise SheetError(
                f"Rad {number}: rolle må være skiftleder, skjenker eller kokk."
            )
        if bar is not None and (role is PlaceKind.KOKK) != (bar == "Kjøkkenet"):
            raise SheetError(
                f"Rad {number}: kokk hører til Kjøkkenet, og Kjøkkenet har bare kokker."
            )
        leader = get(values, "leder").lower()
        if leader not in YES | NO:
            raise SheetError(f"Rad {number}: Leder må være ja eller nei.")
        cook = get(values, "kokk").lower()
        if cook not in YES | NO:
            raise SheetError(f"Rad {number}: Kokk må være ja eller nei.")
        pours = get(values, "skjenker").lower()
        if pours not in YES | NO:
            raise SheetError(f"Rad {number}: Skjenker må være ja eller nei.")
        leads = get(values, "skiftleder").lower()
        if leads not in YES | NO:
            raise SheetError(f"Rad {number}: Skiftleder må være ja eller nei.")
        if (
            leads in YES
            and bar not in (None, "Kjøkkenet")
            and role is not PlaceKind.SKIFTLEDER
        ):
            raise SheetError(
                f"Rad {number}: kolonnen Skiftleder er for kokker. "
                "I en bar skriver du skiftleder under Rolle."
            )
        testers.append(
            TesterRow(
                row=number,
                first_name=" ".join(parts[:-1]),
                last_name=parts[-1],
                bar=bar,
                role=role,
                leader=leader in YES,
                verv=verv,
                # In Kjøkkenet they are a kokk already, and in a bar a skjenker. On the board
                # only, every column adds to what Rolle says.
                cook=cook in YES and bar != "Kjøkkenet",
                pours=pours in YES and bar in (None, "Kjøkkenet"),
                leads=leads in YES and bar in (None, "Kjøkkenet"),
            )
        )
    return testers


def email_for(tester: TesterRow, taken: set[str]) -> str:
    """first.last@example.dev, with a number when two testers share a name."""
    base = f"{slugify(tester.first_name)}.{slugify(tester.last_name)}"
    email, n = f"{base}{FAKE_DOMAIN}", 2
    while email in taken:
        email, n = f"{base}{n}{FAKE_DOMAIN}", n + 1
    return email


async def _verv_id(session, group_id: int, name: str, now: datetime) -> int:
    """The verv in the group, made if the demo does not have it yet."""
    found = await session.scalar(
        select(assignment_roles.c.id).where(
            and_(
                assignment_roles.c.group_id == group_id, assignment_roles.c.name == name
            )
        )
    )
    if found is not None:
        if name in VERV_POINTS:
            await session.execute(
                update(assignment_roles)
                .where(assignment_roles.c.id == found)
                .values(penguin_points=VERV_POINTS[name])
            )
        return found
    return await session.scalar(
        insert(assignment_roles)
        .values(
            group_id=group_id,
            name=name,
            # As the proposal says: the extra verv for the board counts for nothing on its own.
            penguin_points=VERV_POINTS.get(name, 2),
            created_at=now,
        )
        .returning(assignment_roles.c.id)
    )


async def _give_leader_account(tester: TesterRow, email: str) -> None:
    from app.auth.repository import DatabaseAuthRepository  # noqa: PLC0415

    await DatabaseAuthRepository().create_direct_user_account(
        auth_user_id=dev_auth_user_id(email),
        username=email.removesuffix(FAKE_DOMAIN),
        email=email,
        display_name=tester.name,
        role=UserRole.ADMIN,
    )


async def _link_account(session, email: str, volunteer_id: int) -> bool:
    """Links a leader account to the tester's volunteer profile, so the board knows their own
    bar and opens on it. True when a link was made."""
    # One account per profile: leave it if another account has it already.
    if await session.scalar(
        select(user_accounts.c.id).where(user_accounts.c.volunteer_id == volunteer_id)
    ):
        return False
    result = await session.execute(
        update(user_accounts)
        .where(
            user_accounts.c.email == email,
            user_accounts.c.volunteer_id.is_(None),
        )
        .values(volunteer_id=volunteer_id)
    )
    return bool(result.rowcount)


async def _check_existing(
    session,
    tester: TesterRow,
    email: str,
    volunteer_id: int,
    *,
    semesters: list[str],
    skjenke_id: int,
    bar_ids: dict[str, int],
    now: datetime,
    service: QualificationsService,
    actor,
) -> tuple[bool, bool, bool]:
    """Makes Leder and the verv in Skjenke match the sheet, and adds the qualifications it gives.

    Returns (leader changed, verv or qualifications changed, holds qualifications the sheet
    does not give, which are left as they are).
    """
    role = await session.scalar(
        select(user_accounts.c.role).where(user_accounts.c.email == email)
    )
    change = leader_change(tester.leader, role)
    if change is not None and role is None:
        await _give_leader_account(tester, email)
    elif change is not None:
        await session.execute(
            update(user_accounts)
            .where(user_accounts.c.email == email)
            .values(role=change.value, updated_at=now)
        )
    group_ids = {**bar_ids, SKJENKE: skjenke_id}
    wanted = {
        (group_ids[group], await _verv_id(session, group_ids[group], name, now))
        for group, name in tester.verv_list()
    }
    verv_changed = False
    for semester in semesters:
        held = {
            row.id: (row.group_id, row.role_id)
            for row in (
                await session.execute(
                    select(
                        role_assignments.c.id,
                        role_assignments.c.group_id,
                        role_assignments.c.role_id,
                    ).where(
                        role_assignments.c.volunteer_id == volunteer_id,
                        role_assignments.c.semester == semester,
                        role_assignments.c.group_id.in_(list(group_ids.values())),
                    )
                )
            ).all()
        }
        extra = [row_id for row_id, verv in held.items() if verv not in wanted]
        if extra:
            await session.execute(
                delete(role_assignments).where(role_assignments.c.id.in_(extra))
            )
        for group_id, verv_id in wanted - set(held.values()):
            await session.execute(
                insert(role_assignments).values(
                    volunteer_id=volunteer_id,
                    group_id=group_id,
                    role_id=verv_id,
                    semester=semester,
                    contract_signed=True,
                    created_at=now,
                )
            )
        verv_changed = verv_changed or bool(extra) or bool(wanted - set(held.values()))
    held_kinds = {
        tuple(row)
        for row in (
            await session.execute(
                select(
                    volunteer_qualifications.c.place_kind,
                    volunteer_qualifications.c.group_id,
                ).where(
                    volunteer_qualifications.c.volunteer_id == volunteer_id,
                    volunteer_qualifications.c.status
                    == QualificationStatus.APPROVED.value,
                )
            )
        ).all()
    }
    wanted = qualification_kinds(tester, skjenke_id, bar_ids)
    wanted_kinds = {(kind.value, group_id) for kind, group_id in wanted}
    for kind, group_id in wanted:
        if (kind.value, group_id) not in held_kinds:
            await service.set_qualification(
                volunteer_id=volunteer_id,
                place_kind=kind,
                group_id=group_id,
                status=QualificationStatus.APPROVED,
                actor=actor,
            )
            verv_changed = True
    return change is not None, verv_changed, bool(held_kinds - wanted_kinds)


async def add_testers(database_url: str, testers: list[TesterRow]) -> Run:
    """Adds the testers not already there, and makes Leder match for those who are."""
    check_database_target(database_url, os.environ.get(CONFIRM_ENV))
    runtime = build_database_runtime(
        Settings(database_url=database_url, app_env="development")
    )
    admin_email = os.environ.get("DEV_ADMIN_EMAIL", "dev@kvarteret.dev")
    actor = Actor(auth_user_id=dev_auth_user_id(admin_email), is_admin=True)
    today = datetime.now(UTC).date()
    semesters = sorted({semester_of(today), semester_of(today + timedelta(days=120))})
    results: list[tuple[TesterRow, str, bool]] = []
    leader_changes = 0
    differing_rows: list[int] = []
    verv_fixed = 0
    linked = 0
    try:
        async with session_scope(runtime) as session:
            await ensure_only_fake_people(session)
            skjenke_id = await session.scalar(
                select(groups.c.id).where(groups.c.name == "Skjenkegruppen")
            )
            bar_ids = dict(
                (
                    await session.execute(
                        select(groups.c.name, groups.c.id).where(
                            groups.c.parent_group_id == skjenke_id,
                            groups.c.name.in_(list(MEMBER_VERV)),
                        )
                    )
                ).all()
            )
            if skjenke_id is None or set(bar_ids) != set(MEMBER_VERV):
                raise SeedRefused(
                    "The demo has no Skiftlista bars yet: run scripts/dev/bootstrap.py first."
                )
            course_ids = list(
                (
                    await session.scalars(
                        select(courses.c.id).where(
                            courses.c.name.in_(["Brannvernkurs"])
                        )
                    )
                ).all()
            )
            existing = {
                row.email: (row.id, row.first_name, row.last_name)
                for row in (
                    await session.execute(
                        select(
                            volunteer_records.c.id,
                            volunteer_records.c.email,
                            volunteer_records.c.first_name,
                            volunteer_records.c.last_name,
                        )
                    )
                ).all()
            }
            accounts = set((await session.scalars(select(user_accounts.c.email))).all())

        service = QualificationsService(QualificationsRepository())
        taken = set(existing) | accounts
        now = datetime.now(UTC)
        for tester in testers:
            # The same name again is the same tester: nothing new is made.
            same = next(
                (
                    email
                    for email, (_, first, last) in existing.items()
                    if first == tester.first_name
                    and last == tester.last_name
                    and email.startswith(
                        f"{slugify(tester.first_name)}.{slugify(tester.last_name)}"
                    )
                ),
                None,
            )
            if same is not None:
                async with session_scope(runtime) as session:
                    changed, fixed, differs = await _check_existing(
                        session,
                        tester,
                        same,
                        existing[same][0],
                        semesters=semesters,
                        skjenke_id=skjenke_id,
                        bar_ids=bar_ids,
                        now=now,
                        service=service,
                        actor=actor,
                    )
                async with session_scope(runtime) as session:
                    linked += await _link_account(session, same, existing[same][0])
                leader_changes += changed
                verv_fixed += fixed
                if differs:
                    differing_rows.append(tester.row)
                results.append((tester, same, False))
                continue
            email = email_for(tester, taken)
            taken.add(email)
            async with session_scope(runtime) as session:
                volunteer_id = await session.scalar(
                    insert(volunteer_records)
                    .values(
                        first_name=tester.first_name,
                        last_name=tester.last_name,
                        email=email,
                        birth_date=date(2000, 1, 1),
                        # "Annet": the sheet says nothing about it, and a name is no guide.
                        gender="A",
                        created_at=now,
                    )
                    .returning(volunteer_records.c.id)
                )
                group_ids = {**bar_ids, SKJENKE: skjenke_id}
                for group_name, verv_name in tester.verv_list():
                    verv_id = await _verv_id(
                        session, group_ids[group_name], verv_name, now
                    )
                    for semester in semesters:
                        await session.execute(
                            insert(role_assignments).values(
                                volunteer_id=volunteer_id,
                                group_id=group_ids[group_name],
                                role_id=verv_id,
                                semester=semester,
                                contract_signed=True,
                                created_at=now,
                            )
                        )
                for course_id in course_ids:
                    await session.execute(
                        insert(course_completions).values(
                            volunteer_id=volunteer_id,
                            course_id=course_id,
                            completed_semester=semesters[0],
                            created_at=now,
                        )
                    )
                for kind, qualified_in in qualification_kinds(
                    tester, skjenke_id, bar_ids
                ):
                    await service.set_qualification(
                        volunteer_id=volunteer_id,
                        place_kind=kind,
                        group_id=qualified_in,
                        status=QualificationStatus.APPROVED,
                        actor=actor,
                    )
                if tester.leader:
                    await _give_leader_account(tester, email)
            async with session_scope(runtime) as session:
                linked += await _link_account(session, email, volunteer_id)
            existing[email] = (volunteer_id, tester.first_name, tester.last_name)
            results.append((tester, email, True))
    finally:
        await runtime.aclose()
    return Run(results, leader_changes, differing_rows, verv_fixed, linked)


def write_logins(sheet: Path, results: list[tuple[TesterRow, str, bool]]) -> Path:
    """Who logs in with which email, next to the sheet."""
    out = sheet.with_name(f"{sheet.stem}-innlogging.xlsx")
    book = Workbook()
    page = book.active
    page.title = "Innlogging"
    page.append(
        [
            "Navn",
            "E-post",
            "Verv",
            "Bar",
            "Rolle",
            "Kokk",
            "Skiftleder",
            "Skjenker",
            "Leder",
        ]
    )
    for tester, email, _ in results:
        page.append(
            [
                tester.name,
                email,
                tester.verv or "",
                tester.bar or "Ingen (bare styret)",
                tester.role.value,
                "ja" if tester.cook else "nei",
                "ja" if tester.leads else "nei",
                "ja" if tester.pours else "nei",
                "ja" if tester.leader else "nei",
            ]
        )
    widths = (28, 38, 24, 16, 12, 8, 10, 10, 8)
    for column, width in zip("ABCDEFGHI", widths, strict=True):
        page.column_dimensions[column].width = width
    book.save(out)
    return out


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Bruk: demo_testers.py <testere.xlsx>")
    sheet = Path(sys.argv[1])
    try:
        testers = read_testers(sheet)
    except SheetError as error:
        raise SystemExit(str(error)) from None
    if not testers:
        raise SystemExit("Fant ingen navn i arket.")
    try:
        run = asyncio.run(
            add_testers(os.environ.get("DEV_DATABASE_URL", DEFAULT_URL), testers)
        )
    except SeedRefused as refusal:
        raise SystemExit(f"Refused: {refusal}") from None
    print(summary(run))
    print(f"Innlogging: {write_logins(sheet, run.results)}")


def summary(run: Run) -> str:
    """What the run did, in counts and row numbers only."""
    added = [r for r in run.results if r[2]]
    lines = [
        f"{len(added)} nye testere, {len(run.results) - len(added)} fantes fra før, "
        f"{sum(1 for t, _, _ in added if t.leader)} nye ledere, "
        f"{run.leader_changes} endret Leder, {run.verv_fixed} fikk verv eller kvalifikasjoner rettet etter arket."
    ]
    if run.linked:
        lines.append(f"{run.linked} ledere ble koblet til sin frivilligprofil.")
    if run.differing_rows:
        rows = ", ".join(str(row) for row in run.differing_rows)
        lines.append(
            f"Rad {rows}: har kvalifikasjoner arket ikke gir. De står som de er; "
            "fjern dem på ledersiden om de er feil."
        )
    return "\n".join(lines)


if __name__ == "__main__":
    main()
