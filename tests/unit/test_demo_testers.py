from __future__ import annotations

import sys
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "dev"))

from demo_testers import SheetError, TesterRow, email_for, read_testers  # noqa: E402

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
        (["Kari Nordmann", None, None, "kanskje"], "Rad 2: Leder må være ja eller nei."),
    ],
)
def test_a_bad_row_names_the_row_not_the_person(tmp_path: Path, row, message) -> None:
    path = _sheet(tmp_path, [["Navn", "Bar", "Rolle", "Leder"], row])
    with pytest.raises(SheetError, match=message) as error:
        read_testers(path)
    assert "Nordmann" not in str(error.value)


def test_a_sheet_without_a_name_column_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SheetError, match="Navn"):
        read_testers(_sheet(tmp_path, [["Fornavn", "Etternavn"], ["Kari", "Nordmann"]]))


def test_emails_are_made_from_the_name_and_never_clash() -> None:
    tester = TesterRow(row=2, first_name="Åse Marie", last_name="Ødegård", bar="Stjernesalen",
                    role=PlaceKind.SKJENKER, leader=False)
    taken = {"ase-marie.odegard@example.dev"}
    assert email_for(tester, set()) == "ase-marie.odegard@example.dev"
    assert email_for(tester, taken) == "ase-marie.odegard2@example.dev"
