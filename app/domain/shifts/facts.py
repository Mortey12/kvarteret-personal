"""Loads the facts the rules need, in a few batch queries, and builds ``PlacementFacts``.

The week view, placing, moving and checking all go through ``Facts``, so they apply the same
rules to the same data.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.repository import Row, ShiftsRepository
from app.domain.shifts.rules import (
    OSLO,
    Holding,
    MissingCourse,
    PlaceCoverage,
    PlacementFacts,
    TimeSpan,
    course_is_valid,
    week_start,
)
from app.domain.shifts.tables import WeekState, WishAnswer
from app.shared.semester import get_current_semester_code


def semester_of(day: date) -> int:
    return get_current_semester_code(datetime.combine(day, time(12), tzinfo=OSLO))


def oslo_day(moment: datetime) -> date:
    return moment.astimezone(OSLO).date()


def ancestors(group_id: int, tree: dict[int, tuple[int | None, str]]) -> list[int]:
    """The group and every group above it."""
    chain: list[int] = []
    current: int | None = group_id
    while current is not None and current in tree and current not in chain:
        chain.append(current)
        current = tree[current][0]
    return chain


def descendants(group_id: int, tree: dict[int, tuple[int | None, str]]) -> set[int]:
    """The group and every group below it."""
    found = {group_id}
    changed = True
    while changed:
        changed = False
        for child, (parent, _name) in tree.items():
            if parent in found and child not in found:
                found.add(child)
                changed = True
    return found


def full_name(row: Row) -> str:
    return " ".join(part for part in (row.get("first_name"), row.get("last_name")) if part)


def span_of(shift: Row, placement: Row) -> TimeSpan:
    return TimeSpan(
        shift["id"],
        placement["arrives_at"] or shift["starts_at"],
        placement["leaves_at"] or shift["ends_at"],
    )


def whole_shift(shift: Row) -> TimeSpan:
    return TimeSpan(shift["id"], shift["starts_at"], shift["ends_at"])


def trial_for(
    trials: list[Row], shift: Row, tree: dict[int, tuple[int | None, str]]
) -> Row | None:
    chain = set(ancestors(shift["group_id"], tree))
    return next(
        (t for t in trials if t["group_id"] in chain and shift["starts_at"] < t["trial_ends_at"]),
        None,
    )


_STATUS_RANK = {QualificationStatus.APPROVED: 2, QualificationStatus.IN_TRAINING: 1}


@dataclass(slots=True)
class Facts:
    tree: dict[int, tuple[int | None, str]]
    shifts: dict[int, Row]
    places: dict[int, Row]
    placements: list[Row]
    week_states: dict[tuple[int, date], str]
    pool_groups: dict[int, set[int]]
    # volunteer -> semester -> groups with a verv
    memberships: dict[int, dict[int, set[int]]]
    volunteers: dict[int, Row]
    qualifications: list[Row]
    # group -> required courses for the group and the groups above it
    required: dict[int, list[MissingCourse]]
    completions: dict[int, list[tuple[int, int]]]
    wishes: dict[tuple[int, int], str]
    weekday_wishes: dict[tuple[int, int, int], str]
    weeks_off: dict[tuple[int, date], Row]
    # Placements of the volunteers on any shift near these shifts, from every group.
    nearby: list[Row]
    # volunteer -> their applications on trial (read from the applications module)
    trials: dict[int, list[Row]]

    @classmethod
    async def load(
        cls, repo: ShiftsRepository, shift_rows: list[Row], volunteer_ids: set[int]
    ) -> Facts:
        tree = await repo.group_tree()
        shift_map = {row["id"]: row for row in shift_rows}
        shift_ids = list(shift_map)
        places = {row["id"]: row for row in await repo.places(shift_ids)}
        placements = await repo.placements_on_shifts(shift_ids)
        volunteer_ids = volunteer_ids | {p["volunteer_id"] for p in placements}

        group_ids = {row["group_id"] for row in shift_rows}
        mondays = {week_start(oslo_day(row["starts_at"])) for row in shift_rows}
        week_states = await repo.week_states({(g, m) for g in group_ids for m in mondays})

        pool_groups: dict[int, set[int]] = {}
        for group_id in group_ids:
            settings = await repo.settings(group_id)
            root = (settings or {}).get("pool_group_id") or group_id
            pool_groups[group_id] = descendants(root, tree)

        semesters = {semester_of(oslo_day(row["starts_at"])) for row in shift_rows}
        memberships: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
        for row in await repo.memberships(volunteer_ids, semesters):
            memberships[row["volunteer_id"]][row["semester"]].add(row["group_id"])

        chains = {g: set(ancestors(g, tree)) for g in group_ids}
        all_chain_groups = set().union(*chains.values()) if chains else set()
        qualifications = await repo.qualifications(volunteer_ids, all_chain_groups)
        required = {}
        for group_id, chain in chains.items():
            required[group_id] = [
                MissingCourse(row["id"], row["name"])
                for row in await repo.required_courses(chain)
            ]
        course_ids = {c.course_id for courses in required.values() for c in courses}
        completions: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for row in await repo.completions(volunteer_ids, course_ids):
            completions[row["volunteer_id"]].append((row["course_id"], row["completed_semester"]))

        wishes = {
            (row["volunteer_id"], row["shift_id"]): row["answer"]
            for row in await repo.wishes(volunteer_ids, shift_ids)
        }
        weekday_wishes = {
            (row["volunteer_id"], row["semester"], row["weekday"]): row["answer"]
            for row in await repo.weekday_wishes(volunteer_ids, semesters)
        }
        weeks_off = {
            (row["volunteer_id"], row["week_start"]): row
            for row in await repo.volunteer_weeks(volunteer_ids, mondays)
        }
        nearby: list[Row] = []
        if shift_rows:
            first = min(row["starts_at"] for row in shift_rows)
            last = max(row["ends_at"] for row in shift_rows)
            first_monday = datetime.combine(week_start(oslo_day(first)), time(0), tzinfo=OSLO)
            last_monday = datetime.combine(week_start(oslo_day(last)), time(0), tzinfo=OSLO)
            nearby = await repo.volunteer_placements(
                volunteer_ids, first_monday - timedelta(days=1), last_monday + timedelta(days=8)
            )
        volunteers = {row["id"]: row for row in await repo.volunteers(volunteer_ids)}
        trials: dict[int, list[Row]] = defaultdict(list)
        for row in await repo.trials(volunteer_ids):
            trials[row["volunteer_id"]].append(row)
        return cls(
            tree=tree,
            shifts=shift_map,
            places=places,
            placements=placements,
            week_states=week_states,
            pool_groups=pool_groups,
            memberships=memberships,
            volunteers=volunteers,
            qualifications=qualifications,
            required=required,
            completions=completions,
            wishes=wishes,
            weekday_wishes=weekday_wishes,
            weeks_off=weeks_off,
            nearby=nearby,
            trials=trials,
        )

    def week_state(self, shift: Row) -> WeekState:
        monday = week_start(oslo_day(shift["starts_at"]))
        return WeekState(self.week_states.get((shift["group_id"], monday), WeekState.DRAFT))

    def in_pool(self, volunteer_id: int, shift: Row) -> bool:
        semester = semester_of(oslo_day(shift["starts_at"]))
        groups = self.memberships.get(volunteer_id, {}).get(semester, set())
        return bool(groups & self.pool_groups[shift["group_id"]])

    def trial(self, volunteer_id: int, shift: Row) -> Row | None:
        """The volunteer's trial that covers the shift: a trial verv in the shift's group or a
        group above it, ending after the shift starts."""
        return trial_for(self.trials.get(volunteer_id, []), shift, self.tree)

    def qualification(
        self, volunteer_id: int, shift: Row, place_kind: PlaceKind
    ) -> QualificationStatus | None:
        """The best status for the place kind in the shift's group or a group above it. Someone
        on trial counts as in training, except on skiftleder places."""
        chain = set(ancestors(shift["group_id"], self.tree))
        found = [
            QualificationStatus(row["status"])
            for row in self.qualifications
            if row["volunteer_id"] == volunteer_id
            and row["group_id"] in chain
            and row["place_kind"] == place_kind.value
        ]
        if place_kind is not PlaceKind.SKIFTLEDER and self.trial(volunteer_id, shift):
            found.append(QualificationStatus.IN_TRAINING)
        return max(found, key=_STATUS_RANK.__getitem__, default=None)

    def approved_and_trains(
        self, volunteer_id: int, shift: Row
    ) -> tuple[frozenset[PlaceKind], frozenset[PlaceKind]]:
        """The place kinds the volunteer is approved for in the shift's group or above, and those
        of them they take training shifts for.

        Only approved skiftledere train new skjenkere: the choice is kept on the skjenker
        qualification, but counts only for someone who is also an approved skiftleder.
        """
        chain = set(ancestors(shift["group_id"], self.tree))
        approved: set[PlaceKind] = set()
        trains: set[PlaceKind] = set()
        for row in self.qualifications:
            if row["volunteer_id"] != volunteer_id or row["group_id"] not in chain:
                continue
            if row["status"] != QualificationStatus.APPROVED.value:
                continue
            kind = PlaceKind(row["place_kind"])
            approved.add(kind)
            if row.get("takes_trainees", True):
                trains.add(kind)
        if PlaceKind.SKIFTLEDER not in approved:
            trains.discard(PlaceKind.SKJENKER)
        return frozenset(approved), frozenset(trains)

    def missing_courses(self, volunteer_id: int, shift: Row) -> tuple[MissingCourse, ...]:
        semester = semester_of(oslo_day(shift["starts_at"]))
        valid = {
            course_id
            for course_id, completed in self.completions.get(volunteer_id, [])
            if course_is_valid(completed, semester)
        }
        required = self.required.get(shift["group_id"], [])
        return tuple(c for c in required if c.course_id not in valid)

    def wish(self, volunteer_id: int, shift: Row) -> WishAnswer | None:
        answer = self.wishes.get((volunteer_id, shift["id"]))
        if answer is None:
            day = oslo_day(shift["starts_at"])
            answer = self.weekday_wishes.get((volunteer_id, semester_of(day), day.weekday()))
        return WishAnswer(answer) if answer else None

    def week_off(self, volunteer_id: int, shift: Row) -> bool:
        row = self.weeks_off.get((volunteer_id, week_start(oslo_day(shift["starts_at"]))))
        return bool(row and row["off"])

    def placement_facts(
        self,
        *,
        place_id: int,
        volunteer_id: int,
        by_leader: bool,
        now: datetime,
        span: TimeSpan | None = None,
        ignore: Collection[int] = (),
    ) -> PlacementFacts:
        """Facts for putting ``volunteer_id`` on ``place_id``, ignoring the placements in
        ``ignore`` (the one being moved or changed)."""
        place = self.places[place_id]
        shift = self.shifts[place["shift_id"]]
        place_kind = PlaceKind(place["place_kind"])
        span = span or whole_shift(shift)
        holdings = tuple(
            Holding(p["volunteer_id"], span_of(shift, p), p["absent"])
            for p in self.placements
            if p["place_id"] == place_id and p["id"] not in ignore
        )
        on_shift_already = any(
            p["volunteer_id"] == volunteer_id
            and p["shift_id"] == shift["id"]
            and p["place_id"] != place_id
            and p["id"] not in ignore
            for p in self.placements
        )
        # A volunteer who reported absence still answers for that shift until someone takes
        # their place, so it keeps blocking shifts at the same time that they pick themselves.
        # A leader who places them elsewhere has decided.
        other_spans = tuple(
            TimeSpan(p["shift_id"], p["arrives_at"] or p["starts_at"], p["leaves_at"] or p["ends_at"])
            for p in self.nearby
            if p["volunteer_id"] == volunteer_id
            and (not by_leader or not p["absent"])
            and p["shift_id"] != shift["id"]
            and p["id"] not in ignore
        )
        volunteer = self.volunteers.get(volunteer_id) or {}
        return PlacementFacts(
            place_id=place_id,
            place_kind=place_kind,
            volunteer_id=volunteer_id,
            by_leader=by_leader,
            now=now,
            span=span,
            shift_cancelled=shift["cancelled"],
            week_state=self.week_state(shift),
            holdings=holdings,
            on_shift_already=on_shift_already,
            in_pool=self.in_pool(volunteer_id, shift),
            qualification=self.qualification(volunteer_id, shift, place_kind),
            venue_min_age=shift["min_age"],
            birth_date=volunteer.get("birth_date"),
            missing_courses=self.missing_courses(volunteer_id, shift),
            other_spans=other_spans,
            wish=self.wish(volunteer_id, shift),
            week_off=self.week_off(volunteer_id, shift),
            on_trial=self.trial(volunteer_id, shift) is not None,
        )

    def coverage(self, shift_id: int) -> list[PlaceCoverage]:
        shift = self.shifts[shift_id]
        return [
            PlaceCoverage(
                place_id,
                PlaceKind(place["place_kind"]),
                tuple(
                    Holding(p["volunteer_id"], span_of(shift, p), p["absent"])
                    for p in self.placements
                    if p["place_id"] == place_id
                ),
            )
            for place_id, place in self.places.items()
            if place["shift_id"] == shift_id
        ]
