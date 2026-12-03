"""The suggestion engine: which volunteer to suggest for which free place.

``solve_placements`` is a pure function with no database. The service (``suggest_placements``,
with the leader API) collects the free places, the pool, who is allowed on which place by the
rules, and the wishes, and passes them in. Nothing is placed: the leader accepts or discards.

It is a minimum cost flow (networkx):

    source -> volunteer -> volunteer on a day -> place -> sink

- Each volunteer can take ``capacity`` places in the run, usually what is left of one a week.
- Each volunteer takes at most one place a day, so nobody gets two shifts the same day.
- An edge from a volunteer to a place exists only for pairs the rules allow and that the
  volunteer did not answer ``cannot`` for.
- As many places as possible are filled first; among the ways to do that, the cheapest wins:
  ``want`` before ``can``, people with fewer shifts so far this semester before people with
  more, and places with higher priority (a skiftleder place) before others when not all can be
  filled.
- Credit, earned by taking unpopular or extra shifts and stepping in, makes a volunteer's
  ``want`` shifts cheaper, so they get what they want first. It never adds a shift they did not
  offer: a ``cannot`` has no edge at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

import networkx as nx


class Preference(StrEnum):
    WANT = "want"
    CAN = "can"


# Costs are whole numbers, as the flow solver needs. A "can" costs as much as having had five
# more shifts this semester: someone who wants the shift is preferred unless they have had
# many more.
CAN_COST = 50
SHIFT_SO_FAR_COST = 10
# Each point of credit takes this much off a "want", up to MAX_CREDIT points: at most as much as
# the difference between "want" and "can".
CREDIT_COST = 10
MAX_CREDIT = 5
# Higher priority makes filling the place cheaper, so it is filled first when not all can be.
PRIORITY_STEP = 1000


@dataclass(frozen=True, slots=True)
class EnginePlace:
    place_id: int
    shift_id: int
    day: date
    # Higher is filled first when there are not enough people, e.g. 1 for skiftleder, 0 else.
    priority: int = 0


@dataclass(frozen=True, slots=True)
class EngineVolunteer:
    volunteer_id: int
    # How many places this volunteer may get in the run.
    capacity: int = 1
    # Shifts so far this semester, to spread shifts fairly.
    shifts_so_far: int = 0
    # Points for unpopular or extra shifts and stepping in, worked out by the service.
    credit: int = 0


def solve_placements(
    places: list[EnginePlace],
    volunteers: list[EngineVolunteer],
    allowed: set[tuple[int, int]],
    wishes: dict[tuple[int, int], Preference],
) -> list[tuple[int, int]]:
    """Suggested (place id, volunteer id) pairs.

    The engine trusts its input and checks no rule itself. The caller must therefore leave out
    of ``allowed`` every pair the rules would refuse, and every pair that would get a red
    warning (severity problem), such as another shift the same day in another group or a week
    off. ``wishes`` maps (shift id, volunteer id) to the volunteer's answer; a pair with no
    answer, or ``cannot`` (left out by the caller), gets no edge. Within this run, at most one
    place a day per volunteer is guaranteed here. The result is sorted by place id.
    """
    graph = nx.DiGraph()
    source, sink = "source", "sink"
    by_id = {v.volunteer_id: v for v in volunteers}
    top = max((p.priority for p in places), default=0)

    for place in sorted(places, key=lambda p: p.place_id):
        # Higher priority is cheaper; every cost stays at zero or above.
        graph.add_edge(
            ("place", place.place_id),
            sink,
            capacity=1,
            weight=(top - place.priority) * PRIORITY_STEP,
        )
        for volunteer_id in sorted(by_id):
            if (place.place_id, volunteer_id) not in allowed:
                continue
            preference = wishes.get((place.shift_id, volunteer_id))
            if preference is None:
                continue
            volunteer = by_id[volunteer_id]
            day_node = ("day", volunteer_id, place.day)
            if not graph.has_edge(("volunteer", volunteer_id), day_node):
                graph.add_edge(("volunteer", volunteer_id), day_node, capacity=1, weight=0)
            graph.add_edge(
                day_node,
                ("place", place.place_id),
                capacity=1,
                weight=_cost(preference, volunteer),
            )

    for volunteer in sorted(volunteers, key=lambda v: v.volunteer_id):
        if volunteer.capacity > 0 and graph.has_node(("volunteer", volunteer.volunteer_id)):
            graph.add_edge(
                source, ("volunteer", volunteer.volunteer_id), capacity=volunteer.capacity, weight=0
            )

    if not graph.has_node(source) or not graph.has_node(sink):
        return []
    flow = nx.max_flow_min_cost(graph, source, sink)
    pairs = []
    for node, targets in flow.items():
        if isinstance(node, tuple) and node[0] == "day":
            for target, amount in targets.items():
                if amount:
                    pairs.append((target[1], node[1]))
    return sorted(pairs)


def _cost(preference: Preference, volunteer: EngineVolunteer) -> int:
    """The cost of giving the volunteer this place. Every pair costs the same base, so it stays
    at zero or above with credit taken off, and the base never changes which pairs win."""
    base = MAX_CREDIT * CREDIT_COST
    if preference is Preference.CAN:
        return base + CAN_COST + volunteer.shifts_so_far * SHIFT_SO_FAR_COST
    credit = min(max(volunteer.credit, 0), MAX_CREDIT)
    return base - credit * CREDIT_COST + volunteer.shifts_so_far * SHIFT_SO_FAR_COST
