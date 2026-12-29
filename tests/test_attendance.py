import re
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from classroom_grader import cli

SESSIONS = ("15 Sep 2026 10.15AM", "17 Sep 2026 10.15AM")
# As an attendance list is exported: the column names below a title and a group.
ATTENDANCE = [
    ("Attendance",),
    ("Group", "All participants"),
    (),
    ("Last name", "First name", "School", *SESSIONS, "P", "L", "E", "A")
    + ("Taken sessions",),
    ("Anderson", "Alice Maria", "SCI", "P", "P", 12, 0, 0, 0, "=F5+G5"),
    ("Bergmann", "Bob", "SCI", "A", "A", 0, 0, 0, 2, None),
    ("De Vries", "Carol Ann", "ENG", "P", "L", 6, 1, 0, 0, 7),
    ("Example", "Erin", "SCI", "P", "P", 4, 0, 0, 0, 4),
    ("Foster", "Frank", "ENG", "P", "P", 3, 0, 0, 0, 3),
    ("Maria", "Anna", "SCI", "P", "P", 4, 0, 0, 0, 4),
    ("Green", "Gina", "SCI", "P", "P", 5, 0, 0, 0, 5),
    ("Green", "Gina", "ENG", "P", "P", 1, 0, 0, 0, 1),
    ("Holm", "Hank", "SCI", "P", "P", 2, 0, 0, 0, "x"),
    ("Holm", "Hank Olavi", "ENG", "P", "P", 5, 0, 0, 0, 5),
    ("Iso", "Ivan", "ENG", "P", "P", 1, 0, 0, 0, "1e1000000"),
    ("Jonsson", "Jan", "ENG", "P", "P", 1, 0, 0, 0, "1e-400"),
    ("Koski", "Kai", "ENG", "P", "P", 1, 0, 0, 0, "1_2"),
    ("Lehtinen", "Liisa", "SCI", "P", "P", 2, 0, 0, 0, 2),
    ("Summary", None, None, None, None, 33, 1, 0, 2, 34),
]


def cache_result(path, cell, value):
    """Store ``value`` as the result of the formula in ``cell``, as Excel does."""
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    name = "xl/worksheets/sheet1.xml"
    pattern = rf'(<c r="{cell}"><f>[^<]*</f>)<v(?: />|></v>)'
    xml, count = re.subn(pattern, rf"\g<1><v>{value}</v>", files[name].decode())
    assert count == 1
    files[name] = xml.encode()
    with zipfile.ZipFile(path, "w") as archive:
        for file, data in files.items():
            archive.writestr(file, data)


def save_rows(path, title, rows):
    """Write ``rows`` into a new workbook at ``path`` whose sheet is ``title``."""
    workbook = Workbook()
    workbook.active.title = title
    for row in rows:
        workbook.active.append(row)
    workbook.save(path)


@pytest.fixture
def attendance_course(course, monkeypatch):
    """A course folder with a grading spreadsheet and an attendance list."""
    monkeypatch.chdir(course)
    save_rows(
        course / "grading.xlsx",
        "Grading",
        [
            ("user", "Lastname", "Firstname", "Extra points (attendance)"),
            ("alice", "Anderson", "Alice", None),
            ("bob", "Bergmann", "Bob", None),
            ("carol", "Vries", "Carol Ann De", 2),  # split as from a chat
            ("dave", None, None, None),
            ("erin", "Example", "Erin", None),
            ("erin2", "Example", "Erin", None),
            ("gina", "Green", "Gina", None),
            ("hank", "Holm", "Hank", None),
            ("anna", "Davis", "Anna Maria", None),  # not Anna Maria of the list
            (
                "annaliisa",
                "Lehtinen",
                "Anna \u2011 Liisa",
                None,
            ),  # not Liisa of the list
            ("=A2", "Foster", "Frank", None),  # a formula is no user
            ("liam", "#N/A", "Liisa", None),  # an error is no name
            ("kim", "=B2", "Kim", None),  # a formula is no name
        ],
    )
    save_rows(course / "attendance.xlsx", "Attendance", ATTENDANCE)
    cache_result(course / "attendance.xlsx", "J5", 12)  # Alice's sessions
    return course


def test_attendance_points_go_into_their_column(attendance_course, capsys):
    args = ["attendance", "grading.xlsx", "--attendance", "attendance.xlsx"]
    assert cli.main([*args, "--output", "points.xlsx"]) == 0
    assert capsys.readouterr().out == (
        "No full name in the spreadsheet, so not looked for in the attendance list:\n"
        "  dave\n"
        "  liam\n"
        "  kim\n"
        "Extra points (attendance), attendance.xlsx: points for 2 of 9 students\n"
        "  Points replaced:\n"
        "    carol: 2 -> 3.5\n"
        "  No points from the attendance list:\n"
        "    bob\n"
        "    gina\n"
        "    anna\n"
        "    annaliisa\n"
        "  Unclear; not filled in:\n"
        "    erin: Erin Example\n"
        "    erin2: Erin Example\n"
        "    hank: Hank Holm / Hank Olavi Holm\n"
        "  In the attendance list, not found in the spreadsheet:\n"
        "    Frank Foster: 1.5\n"
        "    Anna Maria: 2.0\n"
        "    Liisa Lehtinen: 1.0\n"
        "  Two students of the same name in the attendance list; not filled in:\n"
        "    Gina Green\n"
        "  No number of sessions taken:\n"
        "    Bob Bergmann: empty\n"
        "    Hank Holm: 'x'\n"
        "    Ivan Iso: '1e1000000'\n"
        "    Jan Jonsson: '1e-400'\n"
        "    Kai Koski: '1_2'\n"
        "Wrote points.xlsx\n"
    )
    sheet = load_workbook(attendance_course / "points.xlsx")["Grading"]
    column = [row[0] for row in sheet.iter_rows(min_row=2, min_col=4, max_col=4)]
    assert [cell.value for cell in column] == [6, None, 3.5, *[None] * 10]
    assert load_workbook(attendance_course / "grading.xlsx")["Grading"]["D4"].value == 2
    # Each session taken gives --session-points.
    assert cli.main([*args, "--session-points", "1", "--output", "one.xlsx"]) == 0
    assert load_workbook(attendance_course / "one.xlsx")["Grading"]["D2"].value == 12


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("no sessions column", "attendance.xlsx has no row with a Taken sessions"),
        ("no first name column", "attendance.xlsx: row 4 needs a last name column"),
        ("no extra points column", "has no column Extra points (attendance) in its"),
        ("two extra points columns", "Extra points (attendance) 2 times"),
        ("two sessions columns", "attendance.xlsx: row 4 has the column Taken"),
        ("output exists", "points.xlsx exists already"),
        ("merged points cell", "Grading: D2 is part of merged cells"),
        ("session points 0", "'0' is not a number above 0"),
    ],
)
def test_attendance_is_refused(attendance_course, capsys, change, message):
    args = ["attendance", "grading.xlsx", "--attendance", "attendance.xlsx"]
    args += ["--output", "points.xlsx"]
    if change == "no sessions column":
        rows = [row[:-1] for row in ATTENDANCE]
        save_rows(attendance_course / "attendance.xlsx", "Attendance", rows)
    elif change == "no first name column":
        header = ATTENDANCE[3][:1] + ATTENDANCE[3][2:]
        rows = [*ATTENDANCE[:3], header, *ATTENDANCE[4:]]
        save_rows(attendance_course / "attendance.xlsx", "Attendance", rows)
    elif change == "no extra points column":
        workbook = load_workbook(attendance_course / "grading.xlsx")
        workbook.active["D1"] = None
        workbook.save(attendance_course / "grading.xlsx")
    elif change == "two extra points columns":
        workbook = load_workbook(attendance_course / "grading.xlsx")
        workbook.active["E1"] = "Extra points (attendance)"
        workbook.save(attendance_course / "grading.xlsx")
    elif change == "two sessions columns":
        header = tuple(
            "Taken sessions" if name == "School" else name for name in ATTENDANCE[3]
        )
        rows = [*ATTENDANCE[:3], header, *ATTENDANCE[4:]]
        save_rows(attendance_course / "attendance.xlsx", "Attendance", rows)
    elif change == "merged points cell":
        workbook = load_workbook(attendance_course / "grading.xlsx")
        workbook.active.merge_cells("D2:D3")  # alice's cell, shared with bob
        workbook.save(attendance_course / "grading.xlsx")
    elif change == "output exists":
        (attendance_course / "points.xlsx").write_bytes(b"")
    if change == "session points 0":
        with pytest.raises(SystemExit) as exit_info:
            cli.main([*args, "--session-points", "0"])
        assert exit_info.value.code == 2
    else:
        assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert change == "output exists" or not (attendance_course / "points.xlsx").exists()
