"""``grader attendance``: the extra points of attended sessions in the grading sheet."""

import argparse
import io
from decimal import Decimal
from pathlib import Path

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.by_name import (
    ListedStudent,
    cell_number,
    fill_by_name,
    read_number,
    sheet_people,
)
from classroom_grader.names import sheet_name_columns
from classroom_grader.registered import Registered, person_columns, person_in_row
from classroom_grader.roster import cell_text
from classroom_grader.settings import SHEET_LAST_COLUMNS
from classroom_grader.sheet import column_number, column_numbers, open_workbook
from classroom_grader.table import printable

HELP = "Copy the extra points of attended sessions into a grading spreadsheet."
EXTRA_POINTS_COLUMN = SHEET_LAST_COLUMNS[2]  # Extra points (attendance)
SESSIONS_COLUMN = "Taken sessions"
SESSION_POINTS = Decimal("0.5")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader attendance`` arguments."""
    parser.add_argument(
        "spreadsheet",
        type=Path,
        help="grading spreadsheet whose first sheet has the columns user, "
        f"Lastname, Firstname and {EXTRA_POINTS_COLUMN}",
    )
    parser.add_argument(
        "--attendance",
        type=Path,
        required=True,
        metavar="FILE",
        help="the attendance list exported as an Excel workbook, with the columns "
        f"Last name, First name and {SESSIONS_COLUMN}",
    )
    parser.add_argument(
        "--session-points",
        type=_session_points,
        default=SESSION_POINTS,
        metavar="POINTS",
        help=f"extra points for each session taken (default {SESSION_POINTS})",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with each student's attendance points.

    The students of the attendance list are found by the names in the
    spreadsheet; their points are their sessions taken times
    ``--session-points``.
    """
    check_new_path(args.output)
    workbook = open_workbook(args.spreadsheet)
    sheet = workbook.worksheets[0]
    columns = sheet_name_columns(sheet, args.spreadsheet)
    where = f"{args.spreadsheet}: the first row of the first sheet, {sheet.title},"
    header = (cell.value for cell in sheet[1])
    column = column_number(header, EXTRA_POINTS_COLUMN, where)
    if column is None:
        raise GraderError(
            f"{args.spreadsheet}: the first sheet, {sheet.title}, has no column "
            f"{EXTRA_POINTS_COLUMN} in its first row"
        )
    students = read_attendance(args.attendance, args.session_points)
    users = sheet_people(sheet, columns)
    if unnamed := users.unnamed():
        print(
            "No full name in the spreadsheet, so not looked for in the attendance list:"
        )
        print("\n".join(f"  {printable(user)}" for user in unnamed))
    fill_by_name(
        sheet,
        column,
        users,
        students,
        heading=f"{EXTRA_POINTS_COLUMN}, {args.attendance}",
        source="attendance list",
        without_points="No number of sessions taken",
    )
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(f"Wrote {printable(str(args.output))}")
    return 0


def read_attendance(path: Path, session_points: Decimal) -> list[ListedStudent]:
    """Return the students of an attendance list with their extra points.

    The list is the first sheet of the Excel workbook ``path``, read as values,
    also where a cell holds a formula. Its first row with a ``Taken sessions``
    column names the columns, and the rows below it with both a last and a
    first name are the students. Each session taken gives ``session_points``.
    Two rows of one name are two students.
    """
    sheet = open_workbook(path, values=True).worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))
    for start, header in enumerate(rows):
        where = f"{path}: row {start + 1}"
        sessions = column_number(header, SESSIONS_COLUMN, where)
        if sessions is not None:
            break
    else:
        raise GraderError(f"{path} has no row with a {SESSIONS_COLUMN} column")
    last, first = person_columns(column_numbers(header), where)
    students: dict[Registered, ListedStudent] = {}
    for row in rows[start + 1 :]:
        person = person_in_row(row, last, first)
        if person is None:
            continue
        if person in students:
            students[person].same_name = True
            continue
        student = students[person] = ListedStudent(person)
        text = cell_text(row, sessions - 1).strip()
        count = read_number(text)
        if count is not None and count >= 0:
            student.points = cell_number(count * session_points)
        if student.points is None:
            student.others.append(repr(text) if text else "empty")
    return list(students.values())


def _session_points(text: str) -> Decimal:
    """Return the points of ``--session-points``, a number above 0."""
    points = read_number(text)
    if points is None or points <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number above 0")
    return points
