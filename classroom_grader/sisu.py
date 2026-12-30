"""``grader sisu``: the grades of a grading spreadsheet as a CSV file for Sisu."""

import argparse
import csv
import io
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.by_name import (
    SheetPeople,
    first_and_last,
    match_users,
    name_cell_text,
    positive_number,
    print_lists,
    read_number,
    sheet_people,
)
from classroom_grader.names import sheet_name_columns
from classroom_grader.registered import (
    CSV_SUFFIXES,
    FIRST_NAME_HEADERS,
    LAST_NAME_HEADERS,
    Registered,
    person_in_row,
)
from classroom_grader.roster import cell_text, read_csv
from classroom_grader.settings import GRADES, SHEET_LAST_COLUMNS
from classroom_grader.sheet import check_workbook_name, column_number, open_workbook
from classroom_grader.table import printable

HELP = "Write the grades of a grading spreadsheet into a CSV file for Sisu."
GRADE_COLUMN = SHEET_LAST_COLUMNS[-1]  # Total grade
STUDENT_NUMBER_HEADERS = ("opiskelijanumero", "student number")
LANGUAGES = ("fi", "sv", "en")
# The columns of Sisu's CSV upload of assessments; each one must be there.
SISU_COLUMNS = (
    "studentNumber",
    "grade",
    "credits",
    "assessmentDate",
    "comment",
    "completionLanguage",
    "transcriptInfo-fi",
    "transcriptInfo-sv",
    "transcriptInfo-en",
)
# The columns that --with-names adds after Sisu's, to check the file.
CHECKING_COLUMNS = ("lastName", "firstNames", "username")
# The signs with which a spreadsheet program may take a cell for a formula, and
# what it may take for the end of a cell before one.
FORMULA_SIGNS = ("=", "+", "-", "@")
CELL_ENDS = re.compile(r"[,;\t\r\n]")
DATE_FORMS = ("%Y-%m-%d", "%d.%m.%Y")
STUDENT_NUMBER = re.compile(r"[A-Za-z0-9]+")
SISU_MAX_BYTES = 2_000_000  # Sisu's limit, 2 MB


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader sisu`` arguments."""
    parser.add_argument(
        "spreadsheet",
        type=Path,
        help="grading spreadsheet whose first sheet has the columns user, "
        f"Lastname, Firstname and {GRADE_COLUMN}",
    )
    parser.add_argument(
        "--students",
        type=Path,
        required=True,
        metavar="FILE",
        help="the course's student list exported from Sisu as a CSV file, with "
        "the columns SUKUNIMI, ETUNIMET and OPISKELIJANUMERO",
    )
    parser.add_argument(
        "--credits",
        type=positive_number,
        required=True,
        help="the course's credits, as in Sisu",
    )
    parser.add_argument(
        "--language",
        choices=LANGUAGES,
        required=True,
        help="language of completion",
    )
    parser.add_argument(
        "--date",
        type=_completion_date,
        required=True,
        help="date of completion that Sisu records, as 2027-01-15 or 15.1.2027",
    )
    parser.add_argument(
        "--with-failed",
        action="store_true",
        help="write the grade 0 too; without it, only grades 1 to 5 are written",
    )
    parser.add_argument(
        "--with-names",
        action="store_true",
        help="add each student's names from the student list and username from "
        "the spreadsheet after Sisu's columns, to check the file; leave it out "
        "for the file to upload",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="CSV file to write; must not exist"
    )


def run(args: argparse.Namespace) -> int:
    """Write the CSV file of each student's grade for Sisu's assessment upload.

    The students of Sisu's list are found by the names in the spreadsheet,
    and each one's grade is that of the spreadsheet's ``Total grade`` column.
    """
    if args.output.suffix.casefold() != ".csv":
        raise GraderError(f"{args.output}: Sisu takes a file whose name ends in .csv")
    check_new_path(args.output)
    check_workbook_name(args.spreadsheet)
    content = args.spreadsheet.read_bytes()
    sheet = open_workbook(args.spreadsheet, values=True, content=content).worksheets[0]
    columns = sheet_name_columns(sheet, args.spreadsheet)
    where = f"{args.spreadsheet}: the first row of the first sheet, {sheet.title},"
    column = column_number((cell.value for cell in sheet[1]), GRADE_COLUMN, where)
    if column is None:
        raise GraderError(
            f"{args.spreadsheet}: the first sheet, {sheet.title}, has no column "
            f"{GRADE_COLUMN} in its first row"
        )
    listed = read_student_numbers(args.students)
    numbers = _clear_numbers(listed)
    users = sheet_people(sheet, columns)
    _check_calculated(args.spreadsheet, content, sheet, (*columns, column))
    _check_student_rows(args.spreadsheet, sheet.title, users)
    lines = {
        user: _report_line(sheet, rows[0], columns, column)
        for user, rows in users.rows.items()
    }
    if unnamed := users.unnamed():
        print("No full name in the spreadsheet, so not looked for in the student list:")
        print("\n".join(f"  {printable(lines[user])}" for user in unnamed))
    found = match_users(users, listed)
    written: list[tuple[str, int, Registered, str]] = []
    failed, without_grade, not_listed, number_unclear, unclear = [], [], [], [], []
    for user in users.people:
        cell = sheet.cell(users.rows[user][0], column).value
        line = lines[user]
        person = found.matched.get(user)
        if user in found.unclear:
            fits = " / ".join(first_and_last(p) for p in found.unclear[user])
            unclear.append(f"{line}; in the student list: {fits}")
            continue
        if person is None:
            not_listed.append(line)
        elif person not in numbers:
            number_unclear.append(line)
        elif (grade := _grade(cell)) is None:
            without_grade.append(line)
        elif grade == 0 and not args.with_failed:
            failed.append(line)
        else:
            written.append((numbers[person], grade, person, user))
    count = f"{len(written)} of {len(users.people)}"
    print(f"{printable(str(args.students))}: grades for {count} students")
    print_lists(
        [
            ("Grade 0; not written without --with-failed", failed),
            (f"No grade from 0 to {GRADES} in the spreadsheet", without_grade),
            ("Name not found in the student list", not_listed),
            ("In the student list, but its student number is unclear", number_unclear),
            ("Unclear; not written", unclear),
            (
                "In the student list, not found in the spreadsheet",
                [first_and_last(p) for p in listed if p not in found.fitting],
            ),
            *_list_problems(listed),
        ]
    )
    # The checking file starts with a BOM, by which Excel reads its accents.
    data = _sisu_csv(written, args).encode("utf-8-sig" if args.with_names else "utf-8")
    if len(data) > SISU_MAX_BYTES:
        raise GraderError(
            f"{args.output}: {len(data)} bytes would be more than Sisu takes, "
            f"{SISU_MAX_BYTES}"
        )
    write_new(args.output, data)
    print(f"Wrote {printable(str(args.output))}")
    return 0


def read_student_numbers(path: Path) -> dict[Registered, set[str]]:
    """Return the student numbers of each name in a student list from Sisu.

    The list is the CSV file that Sisu exports, whose first row names the
    columns: the last and first names (``SUKUNIMI`` and ``ETUNIMET``) and the
    student number (``OPISKELIJANUMERO``), once each. A CSV file keeps the
    numbers as text, with any zeros at their start. A row of another width
    than the first, or a quoted cell without its end, is an error, as in a
    cut-off file. Rows without both names
    are left out; a row without a number gives "". Two numbers for one name
    are two students.
    """
    if path.suffix.casefold() not in CSV_SUFFIXES:
        raise GraderError(f"{path}: give the student list as the CSV file from Sisu")
    rows = read_csv(path, strict=True).rows
    where = f"{path}: the first row"
    last, first, column = (
        _one_column(rows[0], names, what, where)
        for names, what in (
            (LAST_NAME_HEADERS, "last name"),
            (FIRST_NAME_HEADERS, "first name"),
            (STUDENT_NUMBER_HEADERS, "student number"),
        )
    )
    numbers: dict[Registered, set[str]] = {}
    for row_number, row in enumerate(rows[1:], start=2):
        if row and len(row) != len(rows[0]):
            raise GraderError(
                f"{path}: row {row_number} has {len(row)} cells and the first row "
                f"{len(rows[0])}; is the file cut off? Export it from Sisu again"
            )
        person = person_in_row(row, last, first)
        if person is not None:
            numbers.setdefault(person, set()).add(cell_text(row, column - 1).strip())
    return numbers


def _one_column(
    header: Sequence[object], names: Sequence[str], what: str, where: str
) -> int:
    """Return the number of the one column of ``header`` named one of ``names``.

    ``what`` names the column, and ``where`` the header row, for the error
    when there is none or several.
    """
    found = [n for name in names if (n := column_number(header, name, where))]
    if len(found) != 1:
        raise GraderError(f"{where} needs one {what} column ({', '.join(names)})")
    return found[0]


def _clear_numbers(listed: dict[Registered, set[str]]) -> dict[Registered, str]:
    """Return the student number of each name that the list clearly gives one.

    The name has one row's number, or the same number in each of its rows, and
    no other name has that number.
    """
    counts = Counter(number for numbers in listed.values() for number in numbers)
    clear = {}
    for person, numbers in listed.items():
        number = _only_number(numbers)
        if number and STUDENT_NUMBER.fullmatch(number) and counts[number] == 1:
            clear[person] = number
    return clear


def _only_number(numbers: set[str]) -> str | None:
    """Return the number of a name with one, "" for none; None for several."""
    return next(iter(numbers)) if len(numbers) == 1 else None


def _list_problems(
    listed: dict[Registered, set[str]],
) -> list[tuple[str, list[str]]]:
    """Return the report's lists of the student list's unclear numbers."""
    owners: dict[str, list[Registered]] = {}
    for person, numbers in listed.items():
        for number in numbers:
            if STUDENT_NUMBER.fullmatch(number):
                owners.setdefault(number, []).append(person)
    return [
        (
            "Two students of the same name in the student list; not written",
            [first_and_last(p) for p, numbers in listed.items() if len(numbers) > 1],
        ),
        (
            "No student number in the student list",
            [
                f"{first_and_last(p)}: {_cell_text(number)}"
                for p, numbers in listed.items()
                if (number := _only_number(numbers)) is not None
                and not STUDENT_NUMBER.fullmatch(number)
            ],
        ),
        (
            "One student number for several names in the student list; not written",
            [
                f"{number}: {' / '.join(first_and_last(p) for p in people)}"
                for number, people in owners.items()
                if len(people) > 1
            ],
        ),
    ]


def _check_student_rows(path: Path, title: str, users: SheetPeople) -> None:
    """Refuse a username in several rows of the sheet ``title``, case ignored.

    A row with a name but no username is refused too: left out of the matching,
    it could leave its name to another row.
    """
    if users.without_user:
        raise GraderError(
            f"{path}: no username in rows {', '.join(map(str, users.without_user))} "
            f"of {title}, which have a name; give each student their username"
        )
    rows_of: dict[str, list[int]] = {}
    for user, rows in users.rows.items():
        rows_of.setdefault(user.casefold(), []).extend(rows)
    if repeated := [sorted(rows) for rows in rows_of.values() if len(rows) > 1]:
        rows = "; ".join(", ".join(map(str, rows)) for rows in repeated)
        raise GraderError(
            f"{path}: one username in several rows of {title}, rows {rows}; give "
            "each student one row"
        )


def _check_calculated(
    path: Path, content: bytes, sheet: Worksheet, columns: Sequence[int]
) -> None:
    """Refuse a sheet with a column of ``columns`` whose formulas have no results.

    ``sheet`` is the first sheet's values, loaded from ``content``, the
    workbook's file, and ``columns`` are its user, name and grade columns.
    Excel saves the result of every formula, while a workbook that a ``grader``
    command saved last keeps none: its grades, and a username or name that is a
    formula, would read as empty. A formula without a result among others with
    one in its column shows an empty cell, as ``=""`` does.
    """
    formulas = open_workbook(path, content=content, streamed=True).worksheets[0]
    formulas.reset_dimensions()  # the size that the file states may be wrong
    first = min(columns)
    found: dict[int, list[int]] = {column: [] for column in columns}
    walked = formulas.iter_rows(min_row=2, min_col=first, max_col=max(columns))
    for row, cells in enumerate(walked, start=2):
        for column in columns:
            if cells[column - first].data_type == "f":
                found[column].append(row)
    for column, rows in found.items():
        if rows and all(sheet.cell(row, column).value is None for row in rows):
            raise GraderError(
                f"{path}: the formulas of {formulas.title} have no saved results; "
                "open the workbook in Excel, save it, and run grader sisu again"
            )


def _grade(cell: object) -> int | None:
    """Return the whole number from 0 to 5 in a grade cell, or None."""
    text = "" if cell is None or isinstance(cell, bool) else str(cell)
    number = read_number(text)
    if number is None or number != number.to_integral_value():
        return None
    return int(number) if 0 <= number <= GRADES else None


def _report_line(
    sheet: Worksheet, row: int, columns: tuple[int, int, int], grade_column: int
) -> str:
    """Return a student's line of the report: username, name and grade.

    ``columns`` are the sheet's user, Lastname and Firstname columns.
    """
    user, last, first = (name_cell_text(sheet.cell(row, c)) for c in columns)
    name = " ".join(part for part in (first, last) if part) or "no name"
    return f"{user} ({name}): {_cell_text(sheet.cell(row, grade_column).value)}"


def _cell_text(cell: object) -> str:
    """Return a cell's value for the report: "empty", or the value as written."""
    return "empty" if cell in (None, "") else repr(cell)


def _sisu_csv(
    grades: list[tuple[str, int, Registered, str]], args: argparse.Namespace
) -> str:
    """Return the CSV text of Sisu's assessment upload of ``grades``.

    Each grade comes with the student number and name of the student list and
    the username of the spreadsheet; ``--with-names`` adds the last two.
    """
    credits: Decimal = args.credits
    day = args.date.isoformat()
    text = io.StringIO()
    writer = csv.writer(text, delimiter=";")
    writer.writerow([*SISU_COLUMNS, *(CHECKING_COLUMNS if args.with_names else ())])
    for number, grade, person, user in grades:
        cells = [number, grade, f"{credits.normalize():f}", day, ""]
        cells += [args.language, "", "", ""]
        if args.with_names:
            names = [person.last, person.first, user]
            if like_formula := [n for n in names if _like_formula(n)]:
                raise GraderError(
                    f"{args.output}: the name or username {like_formula[0]!r} "
                    "begins as a formula does, which a spreadsheet program would "
                    "calculate; correct it, or leave out --with-names"
                )
            cells += names
        writer.writerow(cells)
    return text.getvalue()


def _like_formula(text: str) -> bool:
    """Return whether a spreadsheet program could calculate a part of ``text``.

    The parts are those between commas, semicolons, tabs and line breaks, which
    a program may take for the ends of cells, with forms such as the full-width
    ＝ read as ``=``. A part is a formula when the first of its characters that
    shows, past spaces and control or other invisible characters, is a sign of
    one.
    """
    for part in CELL_ENDS.split(unicodedata.normalize("NFKC", text)):
        shown = (c for c in part if not (c.isspace() or _invisible(c)))
        if next(shown, "") in FORMULA_SIGNS:
            return True
    return False


def _invisible(char: str) -> bool:
    """Return whether ``char`` is a control or other invisible character."""
    return unicodedata.category(char).startswith("C")


def _completion_date(text: str) -> date:
    """Return the date of ``--date``, given as 2027-01-15 or 15.1.2027."""
    for form in DATE_FORMS:
        try:
            return datetime.strptime(text.strip(), form).date()
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(
        f"{text!r} is not a date such as 2027-01-15 or 15.1.2027"
    )
