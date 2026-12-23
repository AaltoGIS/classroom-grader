"""``grader quizzes``: the points of quiz exports in the grading spreadsheet."""

import argparse
import io
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.course import add_course_option, course_settings
from classroom_grader.names import sheet_name_columns
from classroom_grader.registered import (
    Registered,
    names_in_text,
    person_columns,
    person_in_row,
    pick_unique,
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


@dataclass
class QuizTaker:
    """A student in a quiz export: the best grade of their finished attempts.

    ``others`` holds the states of the attempts without a grade, and ``emails``
    the addresses of the rows, two for two students of the same name.
    """

    person: Registered
    grade: Decimal | None = None
    others: list[str] = field(default_factory=list)
    emails: set[str] = field(default_factory=set)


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
    rows, people = _sheet_people(sheet, columns)
    if unnamed := [user for user in rows if user not in people]:
        print("No full name in the spreadsheet, so not looked for in the quizzes:")
        print("\n".join(f"  {printable(user)}" for user in unnamed))
    for quiz, path, found in takers:
        column = header[quiz.casefold()]
        _fill_quiz(sheet, column, rows, people, found, f"{quiz}, {path}")
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(f"Wrote {args.output}")
    return 0


def read_quiz(path: Path) -> list[QuizTaker]:
    """Return the students of a quiz export, a CSV file or an Excel workbook.

    Its first row names the columns: the last and first name, the grade
    (``Grade`` or ``Grade/50.0``), and optionally the attempt's ``Status`` and
    ``Email address``. A row without both names, such as the overall average,
    is left out; an attempt counts when it is finished and has a grade, a comma
    standing for the decimal point.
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
    takers: dict[Registered, QuizTaker] = {}
    for row in rows[1:]:
        person = person_in_row(row, last, first)
        if person is None:
            continue
        taker = takers.setdefault(person, QuizTaker(person))
        if address := cell_text(row, None if email is None else email - 1).strip():
            taker.emails.add(address.casefold())
        state = cell_text(row, None if status is None else status - 1).strip()
        points = _grade(cell_text(row, grade - 1))
        if state.casefold() not in ("", FINISHED):
            taker.others.append(state)
        elif points is None:
            taker.others.append("no grade")
        elif taker.grade is None or points > taker.grade:
            taker.grade = points
    return list(takers.values())


def _fill_quiz(
    sheet: Worksheet,
    column: int,
    rows: dict[str, list[int]],
    people: dict[str, Registered],
    takers: Sequence[QuizTaker],
    heading: str,
) -> None:
    """Write the grades of ``takers`` into ``column`` and print what happened.

    ``rows`` gives each user's rows and ``people`` the names of the users who
    have one; a quiz taker counts for the user whose name clearly fits theirs.
    """
    graded = [t for t in takers if t.grade is not None and len(t.emails) < 2]
    by_person = {t.person: t for t in graded}
    fits = {
        user: [t.person for t in graded if _same_person(person, t.person)]
        for user, person in people.items()
    }
    matched, unclear = pick_unique({user: fit for user, fit in fits.items() if fit})
    replaced = []
    for user, person in matched.items():
        grade = by_person[person].grade
        for row in rows[user]:
            cell = sheet.cell(row, column)
            if cell.value not in (None, "") and _grade(str(cell.value)) != grade:
                replaced.append(f"{user}: {cell.value} -> {grade}")
            cell.value = grade
    fitting = {person for fit in fits.values() for person in fit}
    handled = matched.keys() | unclear.keys()
    without_points = [user for user in people if user not in handled]
    print(f"{heading}: points for {len(matched)} of {len(people)} students")
    for title, lines in (
        ("Points replaced", replaced),
        ("No points from the quiz", without_points),
        (
            "Unclear; not filled in",
            [f"{u}: {' / '.join(_full(p) for p in fit)}" for u, fit in unclear.items()],
        ),
        (
            "In the quiz, not found in the spreadsheet",
            [
                f"{_full(t.person)}: {t.grade}"
                for t in graded
                if t.person not in fitting
            ],
        ),
        (
            "Two students of the same name in the quiz; not filled in",
            [_full(t.person) for t in takers if len(t.emails) > 1],
        ),
        (
            "No finished attempt with a grade",
            [
                f"{_full(t.person)}: {', '.join(t.others)}"
                for t in takers
                if t.grade is None and len(t.emails) < 2
            ],
        ),
    ):
        if lines:
            print(f"  {title}:")
            print("\n".join(f"    {printable(line)}" for line in lines))


def _same_person(name: Registered, other: Registered) -> bool:
    """Return whether the two names are one person's, as written in two places.

    One name's last name must stand next to one of its first names in the
    other name, which may have more or fewer first names.
    """
    return bool(
        names_in_text(_full(name), [other]) or names_in_text(_full(other), [name])
    )


def _sheet_people(
    sheet: Worksheet, columns: tuple[int, int, int]
) -> tuple[dict[str, list[int]], dict[str, Registered]]:
    """Return the rows of each user in ``sheet`` and the names of those named.

    A user's name is that of their first row with both a Lastname and a
    Firstname; a name without one of them cannot be found in a quiz.
    """
    user_column, last, first = columns
    rows: dict[str, list[int]] = {}
    people: dict[str, Registered] = {}
    for row in range(2, sheet.max_row + 1):
        user = str(sheet.cell(row, user_column).value or "").strip()
        if not user:
            continue
        rows.setdefault(user, []).append(row)
        name = [str(sheet.cell(row, c).value or "").strip() for c in (last, first)]
        if all(name) and user not in people:
            people[user] = Registered(*name)
    return rows, people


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


def _grade(text: str) -> Decimal | None:
    """Return the points in ``text``, such as 32,1 or 32.1; None for none or "-"."""
    try:
        number = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _full(person: Registered) -> str:
    """Return the first names and the last name of ``person``."""
    return f"{person.first} {person.last}"
