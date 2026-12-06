"""Someone on trial counts as in training in the group of their trial verv, until it ends."""

from __future__ import annotations

from datetime import datetime

from app.domain.qualifications.tables import PlaceKind, QualificationStatus
from app.domain.shifts.facts import Facts, trial_for
from app.domain.shifts.rules import OSLO

SKJENKE, STJERNESALEN, GRONDAHLS = 1, 2, 3
TREE = {SKJENKE: (None, "Skjenkegruppen"), STJERNESALEN: (SKJENKE, "Stjernesalen"),
        GRONDAHLS: (SKJENKE, "Grøndahls")}
FRIDAY = datetime(2027, 1, 15, 20, tzinfo=OSLO)
TRIAL = {
    "volunteer_id": 7,
    "group_id": STJERNESALEN,
    "trial_started_at": datetime(2027, 1, 4, tzinfo=OSLO),
    "trial_ends_at": datetime(2027, 1, 25, tzinfo=OSLO),
}


def _shift(group_id: int, starts_at: datetime = FRIDAY) -> dict:
    return {"id": 100, "group_id": group_id, "starts_at": starts_at}


def _facts(qualifications: list[dict] | None = None) -> Facts:
    return Facts(
        tree=TREE, shifts={}, places={}, placements=[], week_states={}, pool_groups={},
        memberships={}, volunteers={}, qualifications=qualifications or [], required={},
        completions={}, wishes={}, weekday_wishes={}, weeks_off={}, nearby=[],
        trials={7: [TRIAL]},
    )


def test_a_trial_covers_shifts_in_its_group_until_it_ends() -> None:
    assert trial_for([TRIAL], _shift(STJERNESALEN), TREE) == TRIAL
    assert trial_for([TRIAL], _shift(GRONDAHLS), TREE) is None
    late = datetime(2027, 1, 26, 20, tzinfo=OSLO)
    assert trial_for([TRIAL], _shift(STJERNESALEN, late), TREE) is None


def test_on_trial_is_in_training_but_never_skiftleder() -> None:
    facts = _facts()
    shift = _shift(STJERNESALEN)
    assert facts.qualification(7, shift, PlaceKind.SKJENKER) is QualificationStatus.IN_TRAINING
    assert facts.qualification(7, shift, PlaceKind.KOKK) is QualificationStatus.IN_TRAINING
    assert facts.qualification(7, shift, PlaceKind.SKIFTLEDER) is None
    assert facts.qualification(7, _shift(GRONDAHLS), PlaceKind.SKJENKER) is None


def test_a_real_qualification_wins_over_the_trial() -> None:
    facts = _facts([{"volunteer_id": 7, "group_id": SKJENKE, "place_kind": "skjenker",
                     "status": "approved"}])
    assert (
        facts.qualification(7, _shift(STJERNESALEN), PlaceKind.SKJENKER)
        is QualificationStatus.APPROVED
    )
