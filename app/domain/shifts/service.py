"""ShiftsService: the one internal service of Skiftlista.

Every function takes an ``actor``. A leader is an Admin, or a Gruppeadmin of the group or a group
above it. A volunteer acts only for themselves, and only in the groups they belong to.
The rules live in ``rules.py``; this file loads facts, applies the rules and writes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.errors import (
    ConfirmationRequiredError,
    GroupNotEnabledError,
    InvalidInputError,
    NoLongerAllowedWarning,
    NotFoundError,
    NotPermittedError,
    OverlappingShiftError,
    PlaceTakenError,
    ShiftCancelledError,
    ShiftEndedError,
    ShiftStartedError,
    ShiftWarning,
    WeekChangedError,
    WeekPublishedError,
    WeekStartedError,
)
from app.domain.shifts.facts import (
    Facts,
    ancestors,
    descendants,
    full_name,
    oslo_day,
    semester_of,
    span_of,
)
from app.domain.shifts.models import (
    Actor,
    AnswerStatus,
    CheckResult,
    ClosedPeriod,
    FreePlace,
    GenerateResult,
    GroupRef,
    GroupSettings,
    OwnPlacement,
    Placement,
    PlacementResult,
    PlacementView,
    PlaceView,
    PoolMember,
    ShiftView,
    Template,
    TrainingProgress,
    Week,
    WeekStatus,
    WishCounts,
    WishItem,
)
from app.domain.shifts.repository import Row, ShiftsRepository
from app.domain.shifts.rules import (
    CONFIRMABLE,
    Holder,
    TimeSpan,
    check_place_count,
    check_placement,
    coverage_warnings,
    generation_dates,
    partial_span,
    shift_times,
    shift_warnings,
    week_bounds,
    week_start,
)
from app.domain.shifts.tables import WeekState, WishAnswer


class ShiftsService:
    def __init__(
        self, repository: ShiftsRepository, clock: Callable[[], datetime] | None = None
    ) -> None:
        self.repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))

    # Access

    async def _tree(self) -> dict[int, tuple[int | None, str]]:
        return await self.repository.group_tree()

    async def _managed(self, actor: Actor) -> set[int] | None:
        """The groups the actor leads, with the groups below them. None: every group (Admin)."""
        if actor.is_admin:
            return None
        if actor.auth_user_id is None:
            return set()
        tree = await self._tree()
        managed: set[int] = set()
        for group_id in await self.repository.managed_group_ids(actor.auth_user_id):
            managed |= descendants(group_id, tree)
        return managed

    async def _leads(self, actor: Actor, group_id: int) -> bool:
        managed = await self._managed(actor)
        return managed is None or group_id in managed

    async def _require_leader(self, actor: Actor, group_id: int) -> None:
        # Permission first, as everywhere: only those who may see a group learn if it exists.
        if not await self._leads(actor, group_id):
            raise NotPermittedError(f"Not a leader of group {group_id}.")
        if group_id not in await self._tree():
            raise NotFoundError("Group", group_id)

    async def _require_enabled(self, group_id: int) -> None:
        settings = await self.repository.settings(group_id)
        if not settings or not settings["enabled"]:
            raise GroupNotEnabledError(group_id)

    async def _own_groups(self, volunteer_id: int, day: date) -> set[int]:
        """Enabled groups whose own members include the volunteer (their bar, not the wider
        pool), for what volunteers see and take themselves."""
        tree = await self._tree()
        member_of = await self.repository.member_group_ids(volunteer_id, semester_of(day))
        enabled = {row["group_id"] for row in await self.repository.enabled_settings()}
        return {g for g in enabled if descendants(g, tree) & member_of}

    def _require_self(self, actor: Actor, volunteer_id: int) -> None:
        if actor.volunteer_id != volunteer_id:
            raise NotPermittedError("A volunteer may only act for themselves.")

    async def _leads_volunteer(self, actor: Actor, volunteer_id: int, day: date) -> bool:
        """Whether the actor leads a group the volunteer belongs to or the group above it."""
        managed = await self._managed(actor)
        if managed is None:
            return True
        tree = await self._tree()
        member_of = await self.repository.member_group_ids(volunteer_id, semester_of(day))
        return any(set(ancestors(g, tree)) & managed for g in member_of)

    async def _shift_of_place(self, place_id: int, *, lock: bool = False) -> tuple[Row, Row]:
        place = await self.repository.place(place_id)
        if place is None:
            raise NotFoundError("Place", place_id)
        shift = await self.repository.shift(place["shift_id"], lock=lock)
        if shift is None:
            raise NotFoundError("Place", place_id)
        return place, shift

    async def _placement_and_shift(self, placement_id: int, *, lock: bool = False) -> tuple[Row, Row]:
        placement = await self.repository.placement(placement_id)
        if placement is None:
            raise NotFoundError("Placement", placement_id)
        shift = await self.repository.shift(placement["shift_id"], lock=lock)
        if shift is None:
            raise NotFoundError("Placement", placement_id)
        return placement, shift

    async def _facts(self, shift: Row, *volunteer_ids: int) -> Facts:
        return await Facts.load(self.repository, [shift], set(volunteer_ids))

    def _coverage(self, facts: Facts, shift_id: int) -> list[ShiftWarning]:
        shift = facts.shifts[shift_id]
        published = facts.week_state(shift) is WeekState.PUBLISHED
        return coverage_warnings(
            TimeSpan(shift_id, shift["starts_at"], shift["ends_at"]),
            facts.coverage(shift_id),
            published=published,
        )

    async def _touch_week(
        self,
        shift: Row,
        actor: Actor,
        *,
        by_leader: bool,
        expected_version: int | None = None,
    ) -> None:
        """Locks the shift's week, refuses if it changed since ``expected_version``, and counts
        the change. A leader's change to a published week is marked "changed after publish"."""
        group_id, monday = shift["group_id"], week_start(oslo_day(shift["starts_at"]))
        row = await self.repository.lock_week(group_id, monday)
        if expected_version is not None and row["version"] != expected_version:
            raise WeekChangedError(row["version"])
        await self.repository.bump_week(
            group_id, monday, actor.auth_user_id if by_leader else None
        )

    # Reading

    async def list_manageable_groups(self, actor: Actor) -> list[GroupRef]:
        tree = await self._tree()
        managed = await self._managed(actor)
        enabled = {row["group_id"] for row in await self.repository.enabled_settings()}
        return sorted(
            (
                GroupRef(group_id, tree[group_id][1])
                for group_id in enabled
                if group_id in tree and (managed is None or group_id in managed)
            ),
            key=lambda g: g.name.casefold(),
        )

    async def get_volunteer_access(self, volunteer_id: int, actor: Actor) -> list[GroupRef]:
        self._require_self(actor, volunteer_id)
        tree = await self._tree()
        groups = await self._own_groups(volunteer_id, oslo_day(self._clock()))
        return sorted((GroupRef(g, tree[g][1]) for g in groups), key=lambda g: g.name.casefold())

    async def get_week(self, group_id: int, week: date, actor: Actor) -> Week:
        await self._require_leader(actor, group_id)
        await self._require_enabled(group_id)
        monday = week_start(week)
        shift_rows, members, facts = await self._load_week(group_id, monday)
        pool = await self._build_pool(group_id, monday, shift_rows, members, facts)
        now = self._clock()
        row = await self.repository.week_row(group_id, monday) or {}
        asked: dict[int, list[int]] = {}
        if row.get("state") == WeekState.PUBLISHED and row.get("published_at"):
            for r in await self.repository.requests(
                [s["id"] for s in shift_rows], row["published_at"]
            ):
                asked.setdefault(r["shift_id"], []).append(r["volunteer_id"])
        views = []
        for shift in shift_rows:
            places, holders = [], []
            for place_id, place in facts.places.items():
                if place["shift_id"] != shift["id"]:
                    continue
                kind = PlaceKind(place["place_kind"])
                placement_views = []
                for p in facts.placements:
                    if p["place_id"] != place_id:
                        continue
                    placement_views.append(self._placement_view(facts, shift, p, now))
                    status = facts.qualification(p["volunteer_id"], shift, kind)
                    if not p["absent"] and status is not None:
                        holders.append(Holder(kind, status))
                places.append(PlaceView(place_id, kind, place["position"], placement_views))
            views.append(
                ShiftView(
                    shift_id=shift["id"],
                    group_id=shift["group_id"],
                    title=shift["title"],
                    venue=shift["venue"],
                    starts_at=shift["starts_at"],
                    ends_at=shift["ends_at"],
                    cancelled=shift["cancelled"],
                    places=places,
                    wish_counts=_count_wishes(shift["id"], pool),
                    warnings=shift_warnings(shift["id"], holders) + self._coverage(facts, shift["id"]),
                    requested_by=sorted(
                        set(asked.get(shift["id"], []))
                        - {
                            p["volunteer_id"]
                            for p in facts.placements
                            if p["shift_id"] == shift["id"] and not p["absent"]
                        }
                    ),
                )
            )
        return Week(
            group_id,
            monday,
            WeekState(row.get("state") or WeekState.DRAFT),
            views,
            version=row.get("version", 0),
            changed_after_publish_at=row.get("changed_after_publish_at"),
            changed_after_publish_by=row.get("changed_after_publish_by"),
        )

    async def list_week_states(
        self, group_id: int, first: date, last: date, actor: Actor
    ) -> list[WeekStatus]:
        """The weeks from ``first`` to ``last`` for the strip at the top of the board."""
        await self._require_leader(actor, group_id)
        first, last = week_start(first), week_start(last)
        if (last - first).days > 7 * 26:
            raise InvalidInputError("last", "at most 26 weeks at a time")
        rows = {r["week_start"]: r for r in await self.repository.week_rows(group_id, first, last)}
        result = []
        monday = first
        while monday <= last:
            row = rows.get(monday) or {}
            result.append(
                WeekStatus(
                    monday,
                    WeekState(row.get("state") or WeekState.DRAFT),
                    row.get("changed_after_publish_at") is not None,
                )
            )
            monday += timedelta(days=7)
        return result

    def _placement_view(self, facts: Facts, shift: Row, p: Row, now: datetime) -> PlacementView:
        """One person on the board, with what the rules say about them now. Refusals become
        ``NoLongerAllowedWarning``: the placement stays, and the leader sees it must be fixed."""
        check = check_placement(
            facts.placement_facts(
                place_id=p["place_id"],
                volunteer_id=p["volunteer_id"],
                by_leader=True,
                now=now,
                span=span_of(shift, p),
                # Compared with everyone else, not with this placement itself.
                ignore={p["id"]},
            ),
            override=True,
        )
        warnings: list[ShiftWarning] = list(check.warnings)
        if not shift["cancelled"]:
            warnings += [
                NoLongerAllowedWarning(p["place_id"], p["volunteer_id"], refusal)
                for refusal in check.refusals
            ]
        return PlacementView(
            placement_id=p["id"],
            place_id=p["place_id"],
            volunteer_id=p["volunteer_id"],
            name=full_name(p),
            arrives_at=p["arrives_at"],
            leaves_at=p["leaves_at"],
            absent=p["absent"],
            absence_message=p["absence_message"],
            wish=facts.wish(p["volunteer_id"], shift),
            warnings=warnings,
        )

    async def get_pool(self, group_id: int, week: date, actor: Actor) -> list[PoolMember]:
        await self._require_leader(actor, group_id)
        monday = week_start(week)
        shift_rows, members, facts = await self._load_week(group_id, monday)
        return await self._build_pool(group_id, monday, shift_rows, members, facts)

    async def _load_week(
        self, group_id: int, monday: date
    ) -> tuple[list[Row], dict[int, Row], Facts]:
        """The week's shifts, the pool's members, and the facts for both, loaded once."""
        tree = await self._tree()
        settings = await self.repository.settings(group_id) or {}
        pool_groups = descendants(settings.get("pool_group_id") or group_id, tree)
        members: dict[int, Row] = {}
        for row in await self.repository.members(pool_groups, semester_of(monday)):
            # Their own group first, when they have a verv there.
            if row["id"] not in members or row["group_id"] == group_id:
                members[row["id"]] = row
        shift_rows = await self.repository.shifts_between({group_id}, *week_bounds(monday))
        facts = await Facts.load(self.repository, shift_rows, set(members))
        return shift_rows, members, facts

    async def _build_pool(
        self,
        group_id: int,
        monday: date,
        shift_rows: list[Row],
        members: dict[int, Row],
        facts: Facts,
    ) -> list[PoolMember]:
        starts, ends = week_bounds(monday)
        month_starts, _ = week_bounds(monday.replace(day=1))
        _, month_ends = week_bounds(monday + timedelta(days=35))
        month_rows = await self.repository.volunteer_placements(
            set(members), month_starts, month_ends
        )
        chain = set(ancestors(group_id, facts.tree))
        settings = await self.repository.settings(group_id) or {}
        required = settings.get("training_shifts_needed") or 3
        in_training = [
            q
            for q in facts.qualifications
            if q["group_id"] in chain and q["status"] == QualificationStatus.IN_TRAINING.value
        ]
        finished = await self._finished_training_shifts(in_training)
        result = []
        for volunteer_id, row in members.items():
            own = [p for p in month_rows if p["volunteer_id"] == volunteer_id and not p["absent"]]
            this_week = [p for p in own if starts <= p["starts_at"] < ends]
            qualifications: dict[PlaceKind, QualificationStatus] = {}
            for q in facts.qualifications:
                if q["volunteer_id"] == volunteer_id and q["group_id"] in chain:
                    kind, status = PlaceKind(q["place_kind"]), QualificationStatus(q["status"])
                    if qualifications.get(kind) is not QualificationStatus.APPROVED:
                        qualifications[kind] = status
            week_row = facts.weeks_off.get((volunteer_id, monday)) or {}
            week_off = bool(week_row.get("off"))
            wishes = {}
            for shift in shift_rows:
                answer = WishAnswer.CANNOT if week_off else facts.wish(volunteer_id, shift)
                if answer is not None:
                    wishes[shift["id"]] = answer
            result.append(
                PoolMember(
                    volunteer_id=volunteer_id,
                    name=full_name(row),
                    member_of=row["group_id"],
                    qualifications=qualifications,
                    shifts_this_week=len(this_week),
                    shifts_this_month=sum(
                        oslo_day(p["starts_at"]).month == monday.month for p in own
                    ),
                    minutes_this_week=sum(_minutes(p) for p in this_week),
                    busy_days=sorted({oslo_day(p["starts_at"]) for p in this_week}),
                    answer_status=_answer_status(len(wishes), len(shift_rows), week_off),
                    training=[
                        TrainingProgress(
                            PlaceKind(q["place_kind"]),
                            finished.get((volunteer_id, q["place_kind"]), 0),
                            required,
                        )
                        for q in in_training
                        if q["volunteer_id"] == volunteer_id
                    ],
                    wishes=wishes,
                    week_off=week_off,
                    week_note=week_row.get("note"),
                )
            )
        return sorted(result, key=lambda m: (m.member_of != group_id, m.name.casefold()))

    async def _finished_training_shifts(self, in_training: list[Row]) -> dict[tuple[int, str], int]:
        """Finished shifts per volunteer and place kind, since their training started, in the
        group the training is for or a group below it."""
        if not in_training:
            return {}
        now = self._clock()
        since = min(q["created_at"] for q in in_training)
        rows = await self.repository.volunteer_placements(
            {q["volunteer_id"] for q in in_training}, since, now
        )
        tree = await self._tree()
        counts: Counter[tuple[int, str]] = Counter()
        for q in in_training:
            groups = descendants(q["group_id"], tree)
            counts[(q["volunteer_id"], q["place_kind"])] = sum(
                1
                for p in rows
                if p["volunteer_id"] == q["volunteer_id"]
                and p["place_kind"] == q["place_kind"]
                and p["group_id"] in groups
                and not p["absent"]
                and p["starts_at"] >= q["created_at"]
                and (p["leaves_at"] or p["ends_at"]) <= now
            )
        return counts

    async def list_free_places(
        self, volunteer_id: int, first: date, last: date, actor: Actor
    ) -> list[FreePlace]:
        self._require_self(actor, volunteer_id)
        groups = await self._own_groups(volunteer_id, oslo_day(self._clock()))
        starts, _ = week_bounds(first)
        _, ends = week_bounds(last)
        now = self._clock()
        shift_rows = [
            s
            for s in await self.repository.shifts_between(groups, starts, ends)
            if not s["cancelled"] and s["starts_at"] > now and first <= oslo_day(s["starts_at"]) <= last
        ]
        facts = await Facts.load(self.repository, shift_rows, set())
        free = []
        for shift in shift_rows:
            if facts.week_state(shift) is not WeekState.PUBLISHED:
                continue
            for place_id, place in facts.places.items():
                held = any(
                    p["place_id"] == place_id and not p["absent"] for p in facts.placements
                )
                if place["shift_id"] == shift["id"] and not held:
                    free.append(
                        FreePlace(
                            place_id,
                            PlaceKind(place["place_kind"]),
                            shift["id"],
                            shift["group_id"],
                            shift["title"],
                            shift["venue"],
                            shift["starts_at"],
                            shift["ends_at"],
                        )
                    )
        return free

    async def list_placements(self, volunteer_id: int, actor: Actor) -> list[OwnPlacement]:
        self._require_self(actor, volunteer_id)
        now = self._clock()
        rows = await self.repository.volunteer_placements(
            {volunteer_id}, now - timedelta(days=1), now + timedelta(days=366)
        )
        # Only published weeks: a draft is the leaders' plan and may still change, so the
        # volunteer sees a shift once its week is published.
        def week_of(r: Row) -> tuple[int, date]:
            return r["group_id"], week_start(oslo_day(r["starts_at"]))

        states = await self.repository.week_states({week_of(r) for r in rows})
        return [
            OwnPlacement(
                placement_id=r["id"],
                place_kind=PlaceKind(r["place_kind"]),
                shift_id=r["shift_id"],
                group_id=r["group_id"],
                title=r["title"],
                venue=r["venue"],
                starts_at=r["starts_at"],
                ends_at=r["ends_at"],
                arrives_at=r["arrives_at"],
                leaves_at=r["leaves_at"],
                absent=r["absent"],
            )
            for r in rows
            if (r["leaves_at"] or r["ends_at"]) > now
            and states.get(week_of(r)) == WeekState.PUBLISHED
        ]

    async def list_wishes(self, volunteer_id: int, month: date, actor: Actor) -> list[WishItem]:
        self._require_self(actor, volunteer_id)
        first = month.replace(day=1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        groups = await self._own_groups(volunteer_id, first)
        starts, _ = week_bounds(first)
        _, ends = week_bounds(last)
        shift_rows = [
            s
            for s in await self.repository.shifts_between(groups, starts, ends)
            if not s["cancelled"] and first <= oslo_day(s["starts_at"]) <= last
        ]
        facts = await Facts.load(self.repository, shift_rows, {volunteer_id})
        return [
            WishItem(
                s["id"], s["group_id"], s["title"], s["starts_at"], s["ends_at"],
                facts.wish(volunteer_id, s),
            )
            for s in shift_rows
            if facts.week_state(s) is WeekState.DRAFT
        ]

    async def check_placement(self, place_id: int, volunteer_id: int, actor: Actor) -> CheckResult:
        _place, shift = await self._shift_of_place(place_id)
        by_leader = await self._leads(actor, shift["group_id"])
        if not by_leader:
            self._require_self(actor, volunteer_id)
            await self._require_own_group(volunteer_id, shift)
        facts = await self._facts(shift, volunteer_id)
        check = check_placement(
            facts.placement_facts(
                place_id=place_id, volunteer_id=volunteer_id, by_leader=by_leader, now=self._clock()
            ),
            override=by_leader,
        )
        return CheckResult(check.refusals, check.warnings)

    async def _require_own_group(self, volunteer_id: int, shift: Row) -> None:
        """Volunteers act only on shifts in their own groups; leaders may place anyone."""
        if shift["group_id"] not in await self._own_groups(
            volunteer_id, oslo_day(shift["starts_at"])
        ):
            raise NotPermittedError("The shift is not in the volunteer's group.")

    # Placing

    async def place_volunteer(
        self,
        place_id: int,
        volunteer_id: int,
        actor: Actor,
        *,
        override: bool = False,
        expected_version: int | None = None,
    ) -> PlacementResult:
        _place, shift = await self._shift_of_place(place_id, lock=True)
        await self._require_enabled(shift["group_id"])
        by_leader = await self._leads(actor, shift["group_id"])
        if not by_leader:
            self._require_self(actor, volunteer_id)
            await self._require_own_group(volunteer_id, shift)
        if await self.repository.volunteer(volunteer_id) is None:
            raise NotFoundError("Volunteer", volunteer_id)
        facts = await self._facts(shift, volunteer_id)
        placement_facts = facts.placement_facts(
            place_id=place_id, volunteer_id=volunteer_id, by_leader=by_leader, now=self._clock()
        )
        check = check_placement(placement_facts, override=override and by_leader)
        if check.refusals:
            # A leader sees every reason a leader may confirm, and confirms with ``override``.
            if by_leader and check.only_confirmable():
                raise ConfirmationRequiredError(check.refusals)
            fixed = [r for r in check.refusals if not isinstance(r, CONFIRMABLE)]
            raise (fixed if by_leader and fixed else check.refusals)[0]
        await self._touch_week(
            shift, actor, by_leader=by_leader, expected_version=expected_version
        )
        # An absent holder stays responsible until someone takes the place, and is then removed.
        await self.repository.delete_placements(
            [
                p["id"]
                for p in facts.placements
                if p["place_id"] == place_id
                and p["absent"]
                and span_of(shift, p).overlaps(placement_facts.span)
            ]
        )
        placement_id = await self.repository.insert_placement(
            place_id, volunteer_id, actor.auth_user_id
        )
        if not by_leader:
            # Taking the place yourself replaces an earlier "cannot".
            await self.repository.set_wish(volunteer_id, shift["id"], WishAnswer.WANT.value)
        return await self._result(placement_id, check.warnings)

    async def _result(self, placement_id: int, warnings: list[ShiftWarning]) -> PlacementResult:
        placement, shift = await self._placement_and_shift(placement_id)
        facts = await self._facts(shift)
        return PlacementResult(
            Placement(
                placement_id,
                placement["place_id"],
                placement["shift_id"],
                placement["volunteer_id"],
                placement["arrives_at"],
                placement["leaves_at"],
                placement["absent"],
            ),
            warnings + self._coverage(facts, shift["id"]),
        )

    async def remove_placement(
        self, placement_id: int, actor: Actor, *, expected_version: int | None = None
    ) -> None:
        _placement, shift = await self._placement_and_shift(placement_id, lock=True)
        await self._require_leader(actor, shift["group_id"])
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        await self.repository.delete_placements([placement_id])

    async def move_placement(
        self,
        placement_id: int,
        target_place_id: int,
        actor: Actor,
        *,
        exchange: bool = False,
        override: bool = False,
        expected_version: int | None = None,
    ) -> PlacementResult:
        """Moves someone to another place, or swaps them with the one person there. Like placing,
        the leader confirms with ``override`` what the rules refuse about the person (for either
        of the two when swapping); time clashes and the age limit still refuse."""
        placement, shift = await self._placement_and_shift(placement_id, lock=True)
        await self._require_leader(actor, shift["group_id"])
        _target, target_shift = await self._shift_of_place(target_place_id, lock=True)
        await self._require_leader(actor, target_shift["group_id"])
        facts = await Facts.load(
            self.repository,
            [shift] if shift["id"] == target_shift["id"] else [shift, target_shift],
            {placement["volunteer_id"]},
        )
        now = self._clock()
        others = [
            p for p in facts.placements if p["place_id"] == target_place_id and not p["absent"]
        ]
        swap = others[0] if exchange and len(others) == 1 else None
        ignore = {placement_id} | ({swap["id"]} if swap else set())
        check = check_placement(
            facts.placement_facts(
                place_id=target_place_id,
                volunteer_id=placement["volunteer_id"],
                by_leader=True,
                now=now,
                ignore=ignore,
            ),
            override=override,
        )
        refusals = list(check.refusals)
        if swap is not None:
            back = check_placement(
                facts.placement_facts(
                    place_id=placement["place_id"],
                    volunteer_id=swap["volunteer_id"],
                    by_leader=True,
                    now=now,
                    ignore=ignore,
                ),
                override=override,
            )
            refusals += back.refusals
        if refusals:
            fixed = [r for r in refusals if not isinstance(r, CONFIRMABLE)]
            if not fixed:
                raise ConfirmationRequiredError(refusals)
            raise fixed[0]
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        if _week_of(target_shift) != _week_of(shift):
            await self._touch_week(target_shift, actor, by_leader=True)
        if swap is not None:
            await self.repository.update_placement(
                swap["id"], place_id=placement["place_id"], arrives_at=None, leaves_at=None
            )
        # Partial times belong to the old place's shift, so they are cleared.
        await self.repository.update_placement(
            placement_id, place_id=target_place_id, arrives_at=None, leaves_at=None
        )
        return await self._result(placement_id, check.warnings)

    async def report_absence(
        self, placement_id: int, actor: Actor, message: str | None = None
    ) -> Placement:
        return await self._set_absence(placement_id, actor, absent=True, message=message)

    async def withdraw_absence(self, placement_id: int, actor: Actor) -> Placement:
        return await self._set_absence(placement_id, actor, absent=False, message=None)

    async def _set_absence(
        self, placement_id: int, actor: Actor, *, absent: bool, message: str | None
    ) -> Placement:
        placement, shift = await self._placement_and_shift(placement_id, lock=True)
        if not await self._leads(actor, shift["group_id"]):
            self._require_self(actor, placement["volunteer_id"])
        if self._clock() >= shift["ends_at"]:
            raise ShiftEndedError()
        await self._touch_week(shift, actor, by_leader=False)
        await self.repository.update_placement(
            placement_id, absent=absent, absence_message=message.strip() if message else None
        )
        return (await self._result(placement_id, [])).placement

    async def set_placement_times(
        self,
        placement_id: int,
        arrives_at: datetime | None,
        leaves_at: datetime | None,
        actor: Actor,
        *,
        expected_version: int | None = None,
    ) -> PlacementResult:
        placement, shift = await self._placement_and_shift(placement_id, lock=True)
        await self._require_leader(actor, shift["group_id"])
        span = partial_span(
            TimeSpan(shift["id"], shift["starts_at"], shift["ends_at"]), arrives_at, leaves_at
        )
        facts = await self._facts(shift, placement["volunteer_id"])
        check = check_placement(
            facts.placement_facts(
                place_id=placement["place_id"],
                volunteer_id=placement["volunteer_id"],
                by_leader=True,
                now=self._clock(),
                span=span,
                ignore={placement_id},
            ),
            override=True,
        )
        # Only the time rules can refuse here; the person is already placed.
        time_refusals = [
            r for r in check.refusals if isinstance(r, PlaceTakenError | OverlappingShiftError)
        ]
        if time_refusals:
            raise time_refusals[0]
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        await self.repository.update_placement(
            placement_id, arrives_at=arrives_at, leaves_at=leaves_at
        )
        return await self._result(placement_id, check.warnings)

    # Wishes and weeks

    async def set_wishes(
        self, volunteer_id: int, answers: list[tuple[int, WishAnswer]], actor: Actor
    ) -> None:
        self._require_self(actor, volunteer_id)
        now = self._clock()
        for shift_id, answer in answers:
            shift = await self.repository.shift(shift_id)
            if shift is None or shift["group_id"] not in await self._own_groups(
                volunteer_id, oslo_day(shift["starts_at"])
            ):
                raise NotFoundError("Shift", shift_id)
            state = await self.repository.week_state(
                shift["group_id"], week_start(oslo_day(shift["starts_at"]))
            )
            if state == WeekState.PUBLISHED:
                raise WeekPublishedError()
            if now >= shift["starts_at"]:
                raise ShiftStartedError()
            await self.repository.set_wish(volunteer_id, shift_id, WishAnswer(answer).value)

    async def set_weekday_wish(
        self, volunteer_id: int, weekday: int, answer: WishAnswer, actor: Actor
    ) -> None:
        self._require_self(actor, volunteer_id)
        if not 0 <= weekday <= 6:
            raise InvalidInputError("weekday", "must be 0 (Monday) to 6 (Sunday)")
        semester = semester_of(oslo_day(self._clock()))
        await self.repository.set_weekday_wish(
            volunteer_id, semester, weekday, WishAnswer(answer).value
        )

    async def set_week_note(
        self, volunteer_id: int, week: date, note: str | None, actor: Actor
    ) -> None:
        monday = week_start(week)
        if actor.volunteer_id != volunteer_id and not await self._leads_volunteer(
            actor, volunteer_id, monday
        ):
            raise NotPermittedError("Not the volunteer or one of their leaders.")
        note = (note or "").strip() or None
        if note and len(note) > 280:
            raise InvalidInputError("note", "at most 280 characters")
        await self.repository.set_volunteer_week(
            volunteer_id, monday, actor.auth_user_id, note=note
        )

    async def set_week_off(self, volunteer_id: int, week: date, off: bool, actor: Actor) -> None:
        monday = week_start(week)
        if not await self._leads_volunteer(actor, volunteer_id, monday):
            raise NotPermittedError("Only a leader of the volunteer may agree a week off.")
        await self.repository.set_volunteer_week(volunteer_id, monday, actor.auth_user_id, off=off)

    async def publish_week(
        self, group_id: int, week: date, actor: Actor, *, expected_version: int | None = None
    ) -> WeekState:
        await self._require_leader(actor, group_id)
        await self._require_enabled(group_id)
        await self._set_state(group_id, week_start(week), WeekState.PUBLISHED, expected_version)
        return WeekState.PUBLISHED

    async def unpublish_week(
        self, group_id: int, week: date, actor: Actor, *, expected_version: int | None = None
    ) -> WeekState:
        await self._require_leader(actor, group_id)
        monday = week_start(week)
        if oslo_day(self._clock()) >= monday:
            raise WeekStartedError()
        await self._set_state(group_id, monday, WeekState.DRAFT, expected_version)
        return WeekState.DRAFT

    async def _set_state(
        self, group_id: int, monday: date, state: WeekState, expected_version: int | None
    ) -> None:
        row = await self.repository.lock_week(group_id, monday)
        if expected_version is not None and row["version"] != expected_version:
            raise WeekChangedError(row["version"])
        await self.repository.set_week_state(group_id, monday, state.value)
        await self.repository.bump_week(group_id, monday, None)

    async def copy_week(self, group_id: int, from_week: date, to_week: date, actor: Actor) -> Week:
        """Copies who works where from one week to the matching shifts of another draft week.

        Shifts match when they come from the same template on the same weekday. A placement is
        copied only when the place is free and the rules allow it; the rest stay free.
        """
        await self._require_leader(actor, group_id)
        await self._require_enabled(group_id)
        source, target = week_start(from_week), week_start(to_week)
        week_row = await self.repository.lock_week(group_id, target)
        if week_row["state"] == WeekState.PUBLISHED:
            raise WeekPublishedError()
        source_shifts = await self.repository.shifts_between({group_id}, *week_bounds(source))
        target_shifts = await self.repository.shifts_between({group_id}, *week_bounds(target))
        source_facts = await Facts.load(self.repository, source_shifts, set())
        by_key = {
            (s["template_id"], oslo_day(s["starts_at"]).weekday()): s
            for s in target_shifts
            if s["template_id"] is not None and not s["cancelled"]
        }
        copies = []
        for shift in source_shifts:
            match = by_key.get((shift["template_id"], oslo_day(shift["starts_at"]).weekday()))
            if match is None:
                continue
            target_places = [p for p in await self.repository.places([match["id"]])]
            for p in source_facts.placements:
                if p["shift_id"] != shift["id"] or p["absent"]:
                    continue
                kind = source_facts.places[p["place_id"]]["place_kind"]
                position = source_facts.places[p["place_id"]]["position"]
                same = [t for t in target_places if t["place_kind"] == kind]
                same.sort(key=lambda t: (t["position"] != position, t["position"]))
                if same:
                    copies.append((match, same[0]["id"], p["volunteer_id"]))
        now = self._clock()
        for shift, place_id, volunteer_id in copies:
            facts = await self._facts(shift, volunteer_id)
            check = check_placement(
                facts.placement_facts(
                    place_id=place_id, volunteer_id=volunteer_id, by_leader=True, now=now
                )
            )
            if not check.refusals:
                await self.repository.insert_placement(place_id, volunteer_id, actor.auth_user_id)
        await self.repository.bump_week(group_id, target, actor.auth_user_id)
        return await self.get_week(group_id, target, actor)

    # Setting up

    async def get_group_settings(self, group_id: int, actor: Actor) -> GroupSettings:
        await self._require_leader(actor, group_id)
        row = await self.repository.settings(group_id)
        if row is None:
            return GroupSettings(group_id, enabled=False, pool_group_id=None)
        return GroupSettings(
            group_id, row["enabled"], row["pool_group_id"], row["training_shifts_needed"]
        )

    async def save_group_settings(self, settings: GroupSettings, actor: Actor) -> GroupSettings:
        await self._require_leader(actor, settings.group_id)
        if settings.pool_group_id is not None:
            tree = await self._tree()
            if settings.group_id not in descendants(settings.pool_group_id, tree):
                raise InvalidInputError(
                    "pool_group_id", "must be the group itself or a group above it"
                )
        if not 1 <= settings.training_shifts_needed <= 20:
            raise InvalidInputError("training_shifts_needed", "must be 1 to 20")
        await self.repository.save_settings(
            settings.group_id,
            settings.enabled,
            settings.pool_group_id,
            settings.training_shifts_needed,
        )
        return settings

    async def list_templates(self, group_id: int, actor: Actor) -> list[Template]:
        await self._require_leader(actor, group_id)
        rows = await self.repository.templates(group_id)
        places = await self.repository.template_places([r["id"] for r in rows])
        return [
            Template(
                template_id=r["id"],
                group_id=r["group_id"],
                venue_id=r["venue_id"],
                title=r["title"],
                weekday=r["weekday"],
                start_time=r["start_time"],
                end_time=r["end_time"],
                active=r["active"],
                places=[PlaceKind(p["place_kind"]) for p in places if p["template_id"] == r["id"]],
            )
            for r in rows
        ]

    async def save_template(self, template: Template, actor: Actor) -> Template:
        await self._require_leader(actor, template.group_id)
        if template.template_id is not None:
            if await self.repository.template_group(template.template_id) != template.group_id:
                raise NotFoundError("Template", template.template_id)
        if not template.title.strip():
            raise InvalidInputError("title", "must not be empty")
        if not 0 <= template.weekday <= 6:
            raise InvalidInputError("weekday", "must be 0 (Monday) to 6 (Sunday)")
        if template.start_time == template.end_time:
            raise InvalidInputError("end_time", "must differ from the start time")
        if not await self.repository.venue_exists(template.venue_id):
            raise InvalidInputError("venue_id", "unknown venue")
        check_place_count(len(template.places))
        template_id = await self.repository.save_template(
            template.template_id,
            {
                "group_id": template.group_id,
                "venue_id": template.venue_id,
                "title": template.title.strip(),
                "weekday": template.weekday,
                "start_time": template.start_time,
                "end_time": template.end_time,
                "active": template.active,
            },
            [PlaceKind(kind).value for kind in template.places],
        )
        return Template(
            template_id,
            template.group_id,
            template.venue_id,
            template.title.strip(),
            template.weekday,
            template.start_time,
            template.end_time,
            template.active,
            list(template.places),
        )

    async def list_closed_periods(self, group_id: int, actor: Actor) -> list[ClosedPeriod]:
        await self._require_leader(actor, group_id)
        return [
            ClosedPeriod(r["id"], r["group_id"], r["starts_on"], r["ends_on"], r["label"])
            for r in await self.repository.closed_periods(group_id)
        ]

    async def add_closed_period(
        self, group_id: int, starts_on: date, ends_on: date, label: str, actor: Actor
    ) -> ClosedPeriod:
        await self._require_leader(actor, group_id)
        if ends_on < starts_on:
            raise InvalidInputError("ends_on", "must not be before the start")
        if not label.strip():
            raise InvalidInputError("label", "must not be empty")
        period_id = await self.repository.add_closed_period(
            group_id, starts_on, ends_on, label.strip()
        )
        return ClosedPeriod(period_id, group_id, starts_on, ends_on, label.strip())

    async def remove_closed_period(self, group_id: int, period_id: int, actor: Actor) -> None:
        await self._require_leader(actor, group_id)
        if not await self.repository.remove_closed_period(period_id, group_id):
            raise NotFoundError("Closed period", period_id)

    async def generate_shifts(
        self, group_id: int, first: date, last: date, actor: Actor, *, dry_run: bool = False
    ) -> GenerateResult:
        await self._require_leader(actor, group_id)
        if last < first:
            raise InvalidInputError("last", "must not be before the first date")
        if (last - first).days > 200:
            raise InvalidInputError("last", "at most 200 days at a time")
        closed = [(p.starts_on, p.ends_on) for p in await self.list_closed_periods(group_id, actor)]
        templates = await self.repository.templates(group_id, active_only=True)
        places = await self.repository.template_places([t["id"] for t in templates])
        range_starts, _ = week_bounds(week_start(first))
        _, range_ends = week_bounds(week_start(last))
        existing = {
            (s["template_id"], oslo_day(s["starts_at"]))
            for s in await self.repository.shifts_between({group_id}, range_starts, range_ends)
        }
        result = GenerateResult(created=[], skipped=[], blocked=[])
        for template in templates:
            kinds = [p["place_kind"] for p in places if p["template_id"] == template["id"]]
            open_days = set(generation_dates(template["weekday"], first, last, closed))
            for day in generation_dates(template["weekday"], first, last, []):
                key = (template["id"], day)
                if day not in open_days:
                    result.blocked.append(key)
                elif key in existing:
                    result.skipped.append(key)
                elif dry_run:
                    result.created.append(key)
                else:
                    starts_at, ends_at = shift_times(
                        day, template["start_time"], template["end_time"]
                    )
                    shift_id = await self.repository.insert_shift(
                        group_id=group_id,
                        template_id=template["id"],
                        venue_id=template["venue_id"],
                        title=template["title"],
                        starts_at=starts_at,
                        ends_at=ends_at,
                        place_kinds=kinds,
                    )
                    (result.created if shift_id is not None else result.skipped).append(key)
        return result

    async def add_place(
        self,
        shift_id: int,
        place_kind: PlaceKind,
        actor: Actor,
        *,
        expected_version: int | None = None,
    ) -> int:
        shift = await self.repository.shift(shift_id, lock=True)
        if shift is None:
            raise NotFoundError("Shift", shift_id)
        await self._require_leader(actor, shift["group_id"])
        _check_open(shift)
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        return await self.repository.add_place(shift_id, PlaceKind(place_kind).value)

    async def remove_place(
        self, place_id: int, actor: Actor, *, expected_version: int | None = None
    ) -> None:
        _place, shift = await self._shift_of_place(place_id, lock=True)
        await self._require_leader(actor, shift["group_id"])
        _check_open(shift)
        facts = await self._facts(shift)
        if any(p["place_id"] == place_id and not p["absent"] for p in facts.placements):
            raise PlaceTakenError()
        check_place_count(sum(1 for p in facts.places.values() if p["shift_id"] == shift["id"]) - 1)
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        await self.repository.delete_place(place_id)

    async def cancel_shift(
        self, shift_id: int, actor: Actor, *, expected_version: int | None = None
    ) -> None:
        shift = await self.repository.shift(shift_id, lock=True)
        if shift is None:
            raise NotFoundError("Shift", shift_id)
        await self._require_leader(actor, shift["group_id"])
        await self._touch_week(shift, actor, by_leader=True, expected_version=expected_version)
        await self.repository.cancel_shift(shift_id)


def _check_open(shift: Row) -> None:
    if shift["cancelled"]:
        raise ShiftCancelledError()


def _count_wishes(shift_id: int, pool: list[PoolMember]) -> WishCounts:
    answers = Counter(member.wishes.get(shift_id) for member in pool)
    return WishCounts(
        want=answers[WishAnswer.WANT],
        can=answers[WishAnswer.CAN],
        cannot=answers[WishAnswer.CANNOT],
        unanswered=answers[None],
    )


def _minutes(placement: Row) -> int:
    starts = placement["arrives_at"] or placement["starts_at"]
    ends = placement["leaves_at"] or placement["ends_at"]
    return int((ends - starts).total_seconds() // 60)


def _answer_status(answered: int, shifts: int, week_off: bool) -> AnswerStatus:
    if week_off or (shifts and answered >= shifts):
        return AnswerStatus.DONE
    return AnswerStatus.STARTED if answered else AnswerStatus.NOT_ANSWERED


def _week_of(shift: Row) -> tuple[int, date]:
    return shift["group_id"], week_start(oslo_day(shift["starts_at"]))
