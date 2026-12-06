from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "shifts"))

from copy_verv_to_qualifications import (  # noqa: E402
    CONFIRM_ENV,
    CopyRefused,
    Verv,
    check_apply,
    format_report,
    main,
    plan_copy,
)

from app.domain.qualifications.tables import PlaceKind  # noqa: E402

SK, SL, KOKK = PlaceKind.SKJENKER, PlaceKind.SKIFTLEDER, PlaceKind.KOKK
URL = "postgresql+asyncpg://postgres:secret@db.example.com:5432/personal"


def test_verv_give_place_kinds_once_per_person() -> None:
    verv = [
        Verv(1, "Barista"),
        Verv(1, "barista "),  # another semester, other spelling
        Verv(2, "Skiftleder"),
        Verv(2, "Pubdyr"),
        Verv(3, "Kokk"),
    ]

    plan = plan_copy(verv, existing=set())

    assert plan.to_add == [(1, SK), (2, SL), (2, SK), (3, KOKK)]
    assert plan.by_verv == {"Barista": 1, "Skiftleder": 1, "Pubdyr": 1, "Kokk": 1}


def test_pensjonist_and_hjelpsom_give_what_their_subgroup_does() -> None:
    bar, kitchen = 2, 4
    verv = [
        Verv(1, "Pensjonist", bar),
        Verv(2, "Pensjonist", kitchen),
        Verv(3, "Hjelpsom", bar),
        Verv(4, "Hjelpsom", kitchen),
    ]

    plan = plan_copy(verv, set(), kitchen_groups=frozenset({kitchen}))

    assert plan.to_add == [(1, SK), (2, KOKK), (3, SK), (4, KOKK)]
    assert plan.by_verv == {
        "Pensjonist": 1,
        "Pensjonist (kitchen)": 1,
        "Hjelpsom": 1,
        "Hjelpsom (kitchen)": 1,
    }


def test_unknown_verv_and_board_verv_give_nothing_and_are_reported() -> None:
    plan = plan_copy([Verv(1, "Økonomiansvarlig"), Verv(2, None), Verv(3, "Barista")], set())

    assert plan.to_add == [(3, SK)]
    assert plan.unrecognised == {"Økonomiansvarlig": 1, "(no verv)": 1}


def test_existing_qualifications_are_left_as_they_are() -> None:
    plan = plan_copy([Verv(1, "Skiftleder")], existing={(1, SL)})

    assert plan.to_add == [(1, SK)]
    assert plan.already == 1


def test_writing_needs_the_whole_target_confirmed() -> None:
    with pytest.raises(CopyRefused) as refused:
        check_apply(URL, None)
    assert "secret" not in str(refused.value)
    with pytest.raises(CopyRefused):
        check_apply(URL, "db.example.com")
    check_apply(URL, "postgres@db.example.com:5432/personal")


def test_the_report_has_counts_and_no_ids_or_names() -> None:
    plan = plan_copy([Verv(4711, "Barista"), Verv(4712, "Leder")], set())

    report = format_report(plan, "Skjenkegruppen", "postgres@db:5432/personal", applied=False)

    assert "4711" not in report
    assert "Barista: 1" in report
    assert "Leder: 1" in report
    assert "Dry run" in report


def test_apply_without_confirmation_is_refused_before_connecting(capsys) -> None:
    assert main(["--apply"], env={"DATABASE_URL": URL}) == 1
    assert CONFIRM_ENV in capsys.readouterr().err
