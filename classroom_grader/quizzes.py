"""``grader quizzes``: the points of quiz exports in the grading spreadsheet."""

import argparse
import io
from collections.abc import Sequence
from pathlib import Path

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.by_name import (
    ListedStudent,
    fill_by_name,
    read_number,
    sheet_people,
)
from classroom_grader.course import add_course_option, course_settings
from classroom_grader.names import sheet_name_columns
from classroom_grader.registered import (
    Registered,
    person_columns,
    person_in_row,
    read_table,
)
from classroom_grader.roster import cell_text
from classroom_grader.settings import SETTINGS_FILE
from classroom_grader.sheet import column_numbers, header_columns, open_workbook
from classroom_grader.table import printable

HELP = "Copy the points of quiz exports into a grading spreadsheet."
FINISHED = "finished"
STATUS_COLUMN = "status"
EMAIL_COLUMNS = ("email address", "email")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader quizzes`` arguments."""
    parser.add_argument(
        "spreadsheet",
        type=Path,
        help="grading spreadsheet whose first sheet has the columns user, "
        "Lastname, Firstname and the quiz columns",
    )
    parser.add_argument(
        "--quiz",
        action="append",
        required=True,
        metavar="COLUMN=FILE",
        help="quiz column of [grading_sheet] in grader.toml and the quiz's "
        "results exported as a CSV file or Excel workbook, as in "
        "Quiz1=quiz-1.csv; repeat for more",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )
    add_course_option(parser)


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with each quiz's points in its column.

    The quiz takers are found by the names in the spreadsheet; each one's best
    finished attempt counts.
    """
    check_new_path(args.output)
    settings = course_settings(args)
    if settings.grading_sheet is None:
        raise GraderError(
            f"{settings.root / SETTINGS_FILE} has no [grading_sheet] table, whose "
            "quizzes name the quiz columns"
        )
    quizzes = _quiz_files(args.quiz, settings.grading_sheet.quizzes)
    workbook = open_workbook(args.spreadsheet)
    sheet = workbook.worksheets[0]
    columns = sheet_name_columns(sheet, args.spreadsheet)
    header = header_columns(sheet)
    if missing := [quiz for quiz, _ in quizzes if quiz.casefold() not in header]:
        raise GraderError(
            f"{args.spreadsheet}: the first sheet, {sheet.title}, has no column "
            f"{', '.join(missing)} in its first row"
        )
    takers = [(quiz, path, read_quiz(path)) for quiz, path in quizzes]
    users = sheet_people(sheet, columns)
    if unnamed := users.unnamed():
        print("No full name in the spreadsheet, so not looked for in the quizzes:")
        print("\n".join(f"  {printable(user)}" for user in unnamed))
    for quiz, path, found in takers:
        fill_by_name(
            sheet,
            header[quiz.casefold()],
            users,
            found,
            heading=f"{quiz}, {path}",
            source="quiz",
            without_points="No finished attempt with a grade",
        )
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(f"Wrote {args.output}")
    return 0


def read_quiz(path: Path) -> list[ListedStudent]:
    """Return the students of a quiz export, a CSV file or an Excel workbook.

    Its first row names the columns: the last and first name, the grade
    (``Grade`` or ``Grade/50.0``), and optionally the attempt's ``Status`` and
    ``Email address``. A row without both names, such as the overall average,
    is left out; an attempt counts when it is finished and has a grade, a comma
    standing for the decimal point. Of a student's attempts, the best counts;
    rows of one name with different e-mail addresses are two students.
    """
    rows, where = read_table(path)
    header = column_numbers(rows[0] if rows else ())
    last, first = person_columns(header, where)
    grade = next(
        (
            n
            for name, n in header.items()
            if name == "grade" or name.startswith("grade/")
        ),
        None,
    )
    if grade is None:
        raise GraderError(f"{where} needs a grade column, such as Grade/50.0")
    status = header.get(STATUS_COLUMN)
    email = next((header[name] for name in EMAIL_COLUMNS if name in header), None)
    takers: dict[Registered, ListedStudent] = {}
    emails: dict[Registered, set[str]] = {}
    for row in rows[1:]:
        person = person_in_row(row, last, first)
        if person is None:
            continue
        taker = takers.setdefault(person, ListedStudent(person))
        if address := cell_text(row, None if email is None else email - 1).strip():
            emails.setdefault(person, set()).add(address.casefold())
        state = cell_text(row, None if status is None else status - 1).strip()
        points = read_number(cell_text(row, grade - 1))
        if state.casefold() not in ("", FINISHED):
            taker.others.append(state)
        elif points is None:
            taker.others.append("no grade")
        elif taker.points is None or points > taker.points:
            taker.points = points
    for person, addresses in emails.items():
        takers[person].same_name = len(addresses) > 1
    return list(takers.values())


def _quiz_files(options: list[str], quizzes: Sequence[str]) -> list[tuple[str, Path]]:
    """Return the quiz column and file of each ``--quiz COLUMN=FILE``.

    A column must be one of ``quizzes`` and given once.
    """
    by_name = {quiz.casefold(): quiz for quiz in quizzes}
    files: dict[str, Path] = {}
    for option in options:
        column, _, path = option.partition("=")
        quiz = by_name.get(column.strip().casefold())
        if not path:
            raise GraderError(
                f"--quiz {option}: give a column and a file, as in Quiz1=quiz-1.csv"
            )
        if quiz is None:
            raise GraderError(
                f"--quiz {option}: {column} is not a quiz column of [grading_sheet] "
                f"in grader.toml: {', '.join(quizzes)}"
            )
        if quiz in files:
            raise GraderError(f"--quiz names {quiz} twice")
        files[quiz] = Path(path)
    return list(files.items())
