from __future__ import annotations

import sys
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "dev"))

from demo_testers import (  # noqa: E402
    Run,
    SheetError,
    TesterRow,
    email_for,
    leader_change,
    qualification_kinds,
    read_testers,
    summary,
)

from app.auth.roles import UserRole  # noqa: E402
from app.domain.qualifications.tables import PlaceKind  # noqa: E402


def _sheet(tmp_path: Path, rows: list[list[object]]) -> Path:
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    path = tmp_path / "testere.xlsx"
    book.save(path)
    return path


def test_reads_names_bars_roles_and_leaders(tmp_path: Path) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Leder", "Navn", "Rolle", "Bar"],
            ["ja", "Kari  Nordmann", "Skiftleder", None],
            [None, "Ola Jakob Hansen", None, "grøndahls"],
            [None, None, None, None],
            ["nei", "Per Kokk", "kokk", "Kjøkkenet"],
        ],
    )
    testers = read_testers(path)
    assert [(t.first_name, t.last_name, t.bar, t.role, t.leader) for t in testers] == [
        ("Kari", "Nordmann", "Stjernesalen", PlaceKind.SKIFTLEDER, True),
        ("Ola Jakob", "Hansen", "Grøndahls", PlaceKind.SKJENKER, False),
        ("Per", "Kokk", "Kjøkkenet", PlaceKind.KOKK, False),
    ]
    assert [t.row for t in testers] == [2, 3, 5]


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (["Kari", None, None, None], "Rad 2: skriv både fornavn og etternavn."),
        (["Kari Nordmann", "Ukjent", None, None], "Rad 2: ukjent bar"),
        (["Kari Nordmann", None, "sjef", None], "Rad 2: rolle må være"),
        (["Kari Nordmann", None, "kokk", None], "Rad 2: kokk hører til Kjøkkenet"),
        (
            ["Kari Nordmann", None, None, "kanskje"],
            "Rad 2: Leder må være ja eller nei.",
        ),
        (
            ["Kari Nordmann", None, None, None, "kanskje"],
            "Rad 2: Kokk må være ja eller nei.",
        ),
        (
            ["Kari Nordmann", None, None, None, None, "kanskje"],
            "Rad 2: Skjenker må være ja eller nei.",
        ),
        (
            ["Kari Nordmann", None, None, None, None, None, "kanskje"],
            "Rad 2: Skiftleder må være ja eller nei.",
        ),
        (
            ["Kari Nordmann", "Grøndahls", "skjenker", None, None, None, "ja"],
            "Rad 2: kolonnen Skiftleder er for kokker.",
        ),
    ],
)
def test_a_bad_row_names_the_row_not_the_person(tmp_path: Path, row, message) -> None:
    header = ["Navn", "Bar", "Rolle", "Leder", "Kokk", "Skjenker", "Skiftleder"]
    path = _sheet(tmp_path, [header, row])
    with pytest.raises(SheetError, match=message) as error:
        read_testers(path)
    assert "Nordmann" not in str(error.value)


def test_a_cook_keeps_the_bar_as_their_group(tmp_path: Path) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Navn", "Bar", "Rolle", "Kokk"],
            ["Kari Nordmann", "Grøndahls", "skiftleder", "ja"],
            ["Ola Hansen", "Stjernesalen", None, None],
            ["Per Kokk", "Kjøkkenet", None, "ja"],
        ],
    )
    testers = read_testers(path)
    assert [t.cook for t in testers] == [True, False, False]
    # Kokk is a qualification only: no verv in Kjøkkenet.
    assert testers[0].verv_list() == [("Grøndahls", "Skiftleder")]


@pytest.mark.parametrize(
    ("wanted", "role", "expected"),
    [
        (True, None, UserRole.ADMIN),
        (True, "Frivillig", UserRole.ADMIN),
        (True, "Admin", None),
        (True, "Gruppeadmin", None),
        (False, "Admin", UserRole.VOLUNTEER),
        (False, "Gruppeadmin", UserRole.VOLUNTEER),
        (False, "Frivillig", None),
        (False, None, None),
    ],
)
def test_leder_in_the_sheet_decides_the_account(wanted, role, expected) -> None:
    assert leader_change(wanted, role) == expected


def _tester(**changes) -> TesterRow:
    values = {
        "row": 2,
        "first_name": "Kari",
        "last_name": "Nordmann",
        "bar": "Grøndahls",
        "role": PlaceKind.SKJENKER,
        "leader": False,
    }
    return TesterRow(**{**values, **changes})


def test_qualifications_follow_role_and_kokk() -> None:
    bars = {"Stjernesalen": 11, "Kjøkkenet": 12, "Grøndahls": 13, "Halvtimen": 14}
    assert qualification_kinds(_tester(), 10, bars) == [(PlaceKind.SKJENKER, 10)]
    assert qualification_kinds(
        _tester(role=PlaceKind.SKIFTLEDER, cook=True), 10, bars
    ) == [
        (PlaceKind.SKJENKER, 10),
        (PlaceKind.SKIFTLEDER, 13),
        (PlaceKind.KOKK, 12),
    ]
    assert qualification_kinds(
        _tester(bar="Kjøkkenet", role=PlaceKind.KOKK), 10, bars
    ) == [(PlaceKind.KOKK, 12)]
    assert qualification_kinds(
        _tester(bar="Kjøkkenet", role=PlaceKind.KOKK, pours=True), 10, bars
    ) == [(PlaceKind.KOKK, 12), (PlaceKind.SKJENKER, 10)]
    assert qualification_kinds(
        _tester(bar="Kjøkkenet", role=PlaceKind.KOKK, leads=True), 10, bars
    ) == [(PlaceKind.KOKK, 12), (PlaceKind.SKJENKER, 10), (PlaceKind.SKIFTLEDER, 10)]


def test_a_kitchen_skiftleder_leads_in_the_bars_from_the_kitchen(
    tmp_path: Path,
) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Navn", "Bar", "Rolle", "Kokk", "Skiftleder"],
            ["Kari Nordmann", "Kjøkkenet", "kokk", None, "ja"],
            ["Ola Hansen", "Grøndahls", "skiftleder", "ja", "ja"],
        ],
    )
    kari, ola = read_testers(path)
    assert (kari.leads, kari.cook, kari.verv_list()) == (
        True,
        False,
        [("Kjøkkenet", "Kokk")],
    )
    # In a bar, Rolle says skiftleder already.
    assert (ola.leads, ola.cook, ola.role) == (False, True, PlaceKind.SKIFTLEDER)


def test_a_kitchen_skjenker_keeps_the_kitchen_as_their_group(tmp_path: Path) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Navn", "Verv", "Bar", "Skjenker"],
            ["Kari Nordmann", "Økonomiansvarlig", "Kjøkkenet", "ja"],
            ["Ola Hansen", None, "Stjernesalen", "ja"],
        ],
    )
    testers = read_testers(path)
    assert [t.pours for t in testers] == [True, False]
    assert testers[0].verv_list() == [
        ("Kjøkkenet", "Kokk"),
        ("Skjenkegruppen", "Økonomiansvarlig"),
    ]


def test_the_summary_gives_counts_and_rows_never_names() -> None:
    run = Run(
        results=[
            (_tester(leader=True), "kari.nordmann@example.dev", True),
            (_tester(row=3, first_name="Ola"), "ola.nordmann@example.dev", False),
        ],
        leader_changes=1,
        differing_rows=[3],
        verv_fixed=1,
    )
    text = summary(run)
    assert (
        "1 nye testere, 1 fantes fra før, 1 nye ledere, 1 endret Leder, "
        "1 fikk verv eller kvalifikasjoner rettet etter arket." in text
    )
    assert "Rad 3:" in text
    assert "Nordmann" not in text


def test_a_board_verv_in_skjenke_with_no_bar_is_on_the_board_only(
    tmp_path: Path,
) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Navn", "Verv", "Bar", "Rolle", "Kokk", "Skiftleder", "Leder"],
            ["Kari Nordmann", "Økonomiansvarlig", None, "kokk", None, "ja", "ja"],
            ["Ola Hansen", "Nestleder", None, "skiftleder", None, None, "ja"],
            ["Per Dahl", "Sosialansvarlig", None, "kokk", None, None, None],
            ["Siri Lie", "Vara", "Stjernesalen", "skiftleder", None, None, None],
            ["Jon Berg", None, None, None, None, None, None],
        ],
    )
    kari, ola, per, siri, jon = read_testers(path)
    bars = {"Stjernesalen": 11, "Kjøkkenet": 12, "Grøndahls": 13, "Halvtimen": 14}
    # No bar and no verv in one: only the board verv, and qualifications from Rolle and the columns.
    assert (kari.bar, kari.verv_list()) == (
        None,
        [("Skjenkegruppen", "Økonomiansvarlig")],
    )
    assert qualification_kinds(kari, 10, bars) == [
        (PlaceKind.KOKK, 12),
        (PlaceKind.SKJENKER, 10),
        (PlaceKind.SKIFTLEDER, 10),
    ]
    assert qualification_kinds(ola, 10, bars) == [
        (PlaceKind.SKJENKER, 10),
        (PlaceKind.SKIFTLEDER, 10),
    ]
    assert qualification_kinds(per, 10, bars) == [(PlaceKind.KOKK, 12)]
    # Vara sits in Skjenkegruppen; with a bar written they are a member there too.
    assert (siri.bar, siri.verv_list()) == (
        "Stjernesalen",
        [("Stjernesalen", "Skiftleder"), ("Skjenkegruppen", "Vara")],
    )
    assert jon.bar == "Stjernesalen"


def test_a_sheet_without_a_name_column_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SheetError, match="Navn"):
        read_testers(_sheet(tmp_path, [["Fornavn", "Etternavn"], ["Kari", "Nordmann"]]))


def test_emails_are_made_from_the_name_and_never_clash() -> None:
    tester = TesterRow(
        row=2,
        first_name="Åse Marie",
        last_name="Ødegård",
        bar="Stjernesalen",
        role=PlaceKind.SKJENKER,
        leader=False,
    )
    taken = {"ase-marie.odegard@example.dev"}
    assert email_for(tester, set()) == "ase-marie.odegard@example.dev"
    assert email_for(tester, taken) == "ase-marie.odegard2@example.dev"


def test_board_verv_sit_where_the_groups_proposal_puts_them(tmp_path: Path) -> None:
    path = _sheet(
        tmp_path,
        [
            ["Navn", "Verv", "Bar", "Rolle"],
            ["Kari Nordmann", "økonomiansvarlig", "Grøndahls", "skiftleder"],
            ["Ola Hansen", "Leder av Halvtimen", None, None],
            ["Per Kokk", "Kokkeleder", None, None],
            ["Siri Dahl", "Personalansvarlig", "Grøndahls", None],
            ["Jon Lie", None, None, None],
        ],
    )
    held = {t.name: (t.bar, t.role, t.verv_list()) for t in read_testers(path)}
    # On Skjenkegruppen's board, working shifts as a skiftleder in Grøndahls.
    assert held["Kari Nordmann"] == (
        "Grøndahls",
        PlaceKind.SKIFTLEDER,
        [("Grøndahls", "Skiftleder"), ("Skjenkegruppen", "Økonomiansvarlig")],
    )
    # A bar's own board verv makes the bar theirs, and puts them on Skjenke's board.
    assert held["Ola Hansen"] == (
        "Halvtimen",
        PlaceKind.SKJENKER,
        [
            ("Halvtimen", "Leder av Halvtimen"),
            ("Skjenkegruppen", "Styremedlem Skjenke"),
        ],
    )
    assert held["Per Kokk"] == (
        "Kjøkkenet",
        PlaceKind.KOKK,
        [("Kjøkkenet", "Kokkeleder"), ("Skjenkegruppen", "Styremedlem Skjenke")],
    )
    assert held["Siri Dahl"][2] == [
        ("Grøndahls", "Personalansvarlig"),
        ("Skjenkegruppen", "Styremedlem Skjenke"),
    ]
    assert held["Jon Lie"] == (
        "Stjernesalen",
        PlaceKind.SKJENKER,
        [("Stjernesalen", "Barista")],
    )


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (["Kari Nordmann", "Sjef", None], "Rad 2: ukjent verv"),
        (
            ["Kari Nordmann", "Leder av Stjernesalen", "Grøndahls"],
            "Rad 2: Leder av Stjernesalen hører til",
        ),
        (
            ["Kari Nordmann", "Personalansvarlig", "Halvtimen"],
            "Rad 2: Personalansvarlig finnes bare i",
        ),
    ],
)
def test_a_verv_that_does_not_fit_the_bar_names_the_row(
    tmp_path: Path, row, message
) -> None:
    with pytest.raises(SheetError, match=message) as error:
        read_testers(_sheet(tmp_path, [["Navn", "Verv", "Bar"], row]))
    assert "Nordmann" not in str(error.value)


def test_summary_counts_linked_leaders():
    run = Run([], 0, [], 0, linked=2)
    assert "2 ledere ble koblet til sin frivilligprofil." in summary(run)
