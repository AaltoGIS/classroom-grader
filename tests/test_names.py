import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from classroom_grader import cli

CHAT = """\
emma.virta  [10:03 AM]
Alice Anderson aliceA
Bob B  [12:47 PM]
Thanks bob
Is Problem 2 about buildings only, bob?
Bob B  [12:49 PM]
Bob Bergman, bob
carol  [1:41 PM]
Carol Ann De Vries (carol-1)
dave  [2:16 PM]
Dave Dent, dave-typo
Frank\u00a0Foster @frank_fs.
Gina\x1b[2J Green, gina
erin  [4:42 PM]
=Erin Example, erin
"""


@pytest.fixture
def spreadsheet(tmp_path):
    """A grading spreadsheet with a row per student; Bob's names are filled in."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Grading"
    sheet.append(["user", "Lastname", "Firstname", "Examiner"])
    for user in ("alicea", "bob", "carol-1", "erin", "frank_fs", "gina"):
        sheet.append([user, None, None, "Emma"])
    sheet["B3"], sheet["C3"] = "Bergmann", "Bob"
    path = tmp_path / "grading.xlsx"
    workbook.save(path)
    (tmp_path / "chat.md").write_text(CHAT, encoding="utf-8")
    return path


def test_names_from_the_chat_go_into_a_copy(spreadsheet, capsys):
    output = spreadsheet.parent / "named.xlsx"
    chat = spreadsheet.parent / "chat.md"
    args = ["names", str(spreadsheet), "--chat", str(chat), "--output", str(output)]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 4 of 6 students\n"
        "No name in the chat:\n"
        "  gina\n"
        "Kept the names already in the spreadsheet:\n"
        "  bob: Bergmann, Bob (the chat: Bob Bergman)\n"
        "Three or more words; check Firstname / Lastname:\n"
        "  carol-1: Carol Ann De / Vries\n"
        "A name with a username that is not in the spreadsheet:\n"
        "  Dave Dent, dave-typo\n"
        f"Wrote {output}\n"
    )
    sheet = load_workbook(output)["Grading"]
    assert [list(row) for row in sheet.iter_rows(min_row=2, values_only=True)] == [
        ["alicea", "Anderson", "Alice", "Emma"],
        ["bob", "Bergmann", "Bob", "Emma"],
        ["carol-1", "Vries", "Carol Ann De", "Emma"],
        ["erin", "Example", "=Erin", "Emma"],
        ["frank_fs", "Foster", "Frank", "Emma"],
        ["gina", None, None, "Emma"],
    ]
    assert sheet["C5"].data_type == "s"
    assert load_workbook(spreadsheet)["Grading"]["B2"].value is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("output exists", "named.xlsx exists already"),
        ("no Firstname", "has no column Firstname in its first row"),
        ("not a workbook", "is not an Excel workbook"),
        ("macro workbook", "is not an Excel workbook (.xlsx)"),
    ],
)
def test_names_are_refused(spreadsheet, capsys, change, message):
    output = spreadsheet.parent / "named.xlsx"
    chat = spreadsheet.parent / "chat.md"
    if change == "output exists":
        output.write_bytes(b"")
    elif change == "no Firstname":
        workbook = load_workbook(spreadsheet)
        workbook.active["C1"] = "First name"
        workbook.save(spreadsheet)
    elif change == "macro workbook":
        spreadsheet = spreadsheet.rename(spreadsheet.with_suffix(".xlsm"))
    else:
        with zipfile.ZipFile(spreadsheet, "w") as archive:
            archive.writestr("notes.txt", "not a workbook")
    args = ["names", str(spreadsheet), "--chat", str(chat), "--output", str(output)]
    assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert change == "output exists" or not output.exists()
