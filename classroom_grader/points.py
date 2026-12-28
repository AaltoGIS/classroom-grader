"""``grader points``: the points of the students' grading templates on GitHub."""

import argparse
import io
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import quote_sheetname
from openpyxl.utils.cell import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.course import (
    add_repo_options,
    course_settings,
    load_roster,
    map_in_parallel,
    select_assignments,
    select_owners,
)
from classroom_grader.github import GitHubError, file_text, require_token
from classroom_grader.repo import repo_name
from classroom_grader.roster import Student
from classroom_grader.settings import (
    LIMITS_SHEET,
    SETTINGS_FILE,
    SHEET_FIRST_COLUMNS,
    Assignment,
    GradingSheet,
    Settings,
)
from classroom_grader.sheet import (
    BOLD_FONT,
    COLUMN_WIDTHS,
    EXAMINER_COLUMN,
    grading_workbook,
)
from classroom_grader.table import state_counts
from classroom_grader.template import (
    TemplatePoints,
    read_points,
    refuse_without_points,
)

HELP = "Collect the points of the students' grading templates on GitHub."
STATES = ("read", "to check", "no grading", "no repo", "failed")
CHECK_WIDTH = 60
# The grading spreadsheet's "Comments / Requires Checking?" and first exercise.
COMMENTS_COLUMN = len(SHEET_FIRST_COLUMNS)
FIRST_EXERCISE_COLUMN = len(SHEET_FIRST_COLUMNS) + 1
_SHEET_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")
_SHEET_MAX_LENGTH = 31
_LAST_ROW = 1048576  # of a sheet in Excel and LibreOffice
# Lastname and Firstname, in the grading sheet and the individual assignment sheets.
_NAME_COLUMNS = ("B", "C")


@dataclass(frozen=True)
class PointsResult:
    """The points in one student's README on GitHub, and what needs a look."""

    student: str
    state: str
    points: TemplatePoints | None = None
    check: str = ""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader points`` arguments."""
    add_repo_options(parser, "every assignment")
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )


def run(args: argparse.Namespace) -> int:
    """Write the grading spreadsheet with the selected students' points.

    Without assignment names, read every assignment with points in grader.toml
    and list the others. Return 1 when a README could not be read.
    """
    check_new_path(args.output)
    settings = course_settings(args)
    spec = settings.grading_sheet
    if spec is None:
        raise GraderError(
            f"{settings.root / SETTINGS_FILE} has no [grading_sheet] table, the "
            'spreadsheet that grader points fills in; add one as in "The grading '
            'spreadsheet" in docs/setting-up-a-course.md'
        )
    exercises = exercise_columns(spec, settings.assignments)
    assignments = select_assignments(
        settings, args.assignments or list(settings.assignments)
    )
    if args.assignments:
        refuse_without_points(assignments)
    elif not any(assignment.points for assignment in assignments):
        raise GraderError(
            "no assignment in grader.toml has points; add them to the "
            'assignments\' tables, such as points = { "Problem 1" = 8 }'
        )
    token = require_token("grader points reads the READMEs")
    roster = load_roster(settings.roster, settings.username_column)
    args.assignments = [a.name for a in assignments if a.points]
    owners = {a.name: names for a, names in select_owners(settings, roster, args)}
    collected = []
    for assignment in assignments:
        heading = assignment.name
        if assignment.name in exercises:
            heading += f" ({exercises[assignment.name]})"
        if assignment.name not in owners:
            print(f"{heading}: no points in grader.toml")
            continue
        read_one = partial(read_student_points, settings, assignment, token=token)
        results = map_in_parallel(read_one, owners[assignment.name], args.jobs)
        print(points_report(heading, results))
        collected.append((assignment, results))
    content = io.BytesIO()
    points_workbook(spec, exercises, roster.students, collected).save(content)
    write_new(args.output, content.getvalue())
    print(f"Wrote {args.output}")
    failed = any(r.state == "failed" for _, results in collected for r in results)
    return 1 if failed else 0


def read_student_points(
    settings: Settings, assignment: Assignment, name: str, *, token: str
) -> PointsResult:
    """Read the points in ``name``'s first feedback file of ``assignment`` on GitHub."""
    path, repo = settings.feedback_files[0], repo_name(assignment, name)
    try:
        text = file_text(settings.organization, repo, path, token)
    except GraderError as error:
        if isinstance(error, GitHubError) and error.status == 404:
            return PointsResult(name, "no repo", check="no repo")
        return PointsResult(name, "failed", check=f"failed: {error}")
    if text is None:
        return PointsResult(name, "no grading", check=f"no {path}")
    points = read_points(settings, assignment, text)
    if points is None:
        return PointsResult(name, "no grading", check="no grading")
    if points.notes:
        return PointsResult(name, "to check", points, "; ".join(points.notes))
    return PointsResult(name, "read", points)


def exercise_columns(
    spec: GradingSheet, assignments: dict[str, Assignment]
) -> dict[str, str]:
    """Return the exercise column of ``spec`` of each individual assignment.

    The individual assignments take the exercise columns in their order in
    grader.toml; one left without a column is an error.
    """
    exercises = list(spec.exercises)
    names = [name for name, a in assignments.items() if a.type != "group"]
    if len(names) > len(exercises):
        raise GraderError(
            "grader points fills the exercise columns of [grading_sheet] with the "
            f"individual assignments in order, but grader.toml has {len(names)} "
            f"({', '.join(names)}) for {len(exercises)} columns "
            f"({', '.join(exercises)})"
        )
    return dict(zip(names, exercises, strict=False))


def points_report(heading: str, results: list[PointsResult]) -> str:
    """Return the counts of one assignment, and the students that need a look."""
    summary = state_counts(STATES, [r.state for r in results])
    lines = [f"{heading}: {summary}"]
    lines.extend(f"  {r.student}: {r.check}" for r in results if r.check)
    return "\n".join(lines)


def points_workbook(
    spec: GradingSheet,
    exercises: dict[str, str],
    students: list[Student],
    collected: list[tuple[Assignment, list[PointsResult]]],
) -> Workbook:
    """Return the grading spreadsheet with the totals, and a sheet per assignment.

    The assignment sheets give each problem's points and a Total that sums
    them once every problem has points. Each individual assignment's column of
    ``exercises`` looks up the student's Total in its sheet, so points changed
    by hand count there too; what needs a look goes into the comments column.
    An individual assignment's sheet looks up the student's names in the
    grading sheet, so names filled in there show in every assignment sheet.
    """
    workbook = grading_workbook(spec, students)
    sheet = workbook[spec.name]
    rows = {s.username.casefold(): row for row, s in enumerate(students, start=2)}
    graders = {s.username.casefold(): s.grader for s in students}
    taken = {spec.name.casefold(), LIMITS_SHEET.casefold()}
    titles = [_sheet_title(assignment.name, taken) for assignment, _ in collected]
    comments: dict[int, list[str]] = {}
    for (assignment, results), title in zip(collected, titles, strict=True):
        if assignment.name not in exercises:
            continue
        column = FIRST_EXERCISE_COLUMN + list(spec.exercises).index(
            exercises[assignment.name]
        )
        total = get_column_letter(_total_column(assignment))
        for row in rows.values():
            sheet.cell(row, column, _user_lookup(title, total, row))
        for r in results:
            if r.check:
                row = rows[r.student.casefold()]
                comments.setdefault(row, []).append(f"{assignment.name}: {r.check}")
    for row, notes in comments.items():
        sheet.cell(row, COMMENTS_COLUMN, "; ".join(notes)).data_type = "s"
    for (assignment, results), title in zip(collected, titles, strict=True):
        sheet = workbook.create_sheet(title)
        group = assignment.type == "group"
        owner = _owner_columns(assignment)
        _append_row(sheet, [*owner, *assignment.points, "Total", "Check"])
        total = _total_column(assignment)
        first, last = (get_column_letter(n) for n in (len(owner) + 1, total - 1))
        for r in results:
            grader = graders.get(r.student.casefold())
            who = [r.student] if group else [r.student, None, None, grader]
            problems = r.points.problems if r.points else {}
            points = [problems.get(problem) for problem in assignment.points]
            _append_row(sheet, [*who, *points, None, r.check or None])
            row = sheet.max_row
            if not group:
                for name in _NAME_COLUMNS:
                    sheet[f"{name}{row}"] = _user_lookup(spec.name, name, row)
            cells = f"{first}{row}:{last}{row}"
            count = len(assignment.points)
            sheet.cell(row, total, f'=IF(COUNT({cells})<{count},"",SUM({cells}))')
        _style_header(sheet)
    return workbook


def _owner_columns(assignment: Assignment) -> tuple[str, ...]:
    """Return the names of the columns before the problems in ``assignment``'s sheet.

    A group assignment's sheet has the team; an individual one's the grading
    sheet's columns from user to Examiner.
    """
    if assignment.type == "group":
        return ("team",)
    return SHEET_FIRST_COLUMNS[:EXAMINER_COLUMN]


def _total_column(assignment: Assignment) -> int:
    """Return the number of the Total column in ``assignment``'s sheet."""
    return len(_owner_columns(assignment)) + len(assignment.points) + 1


def _user_lookup(title: str, column: str, row: int) -> str:
    """Return a formula that gives a user's cell in ``column`` of sheet ``title``.

    The user is in column A of ``row``, and in column A of their row in
    ``title``. Empty without such a row, or when the cell there is empty.
    """
    sheet = quote_sheetname(title)
    # From row 2, so that a username "user" does not find the column names.
    values = f"{sheet}!${column}$2:${column}${_LAST_ROW}"
    users = f"{sheet}!$A$2:$A${_LAST_ROW}"
    found = f"INDEX({values},MATCH($A{row},{users},0))"
    return f'=IFERROR(IF({found}="","",{found}),"")'


def _append_row(sheet: Worksheet, values: list[Any]) -> None:
    """Add a row of ``values``; text stays text, also when it starts with "="."""
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def _style_header(sheet: Worksheet) -> None:
    """Make the column names bold and keep them in view; widen the columns.

    The columns that the grading sheet has too get its widths.
    """
    widths = {**COLUMN_WIDTHS, "Check": CHECK_WIDTH}
    for cell in sheet[1]:
        cell.font = BOLD_FONT
        width = widths.get(cell.value, max(len(cell.value) + 4, 10))
        sheet.column_dimensions[get_column_letter(cell.column)].width = width
    sheet.freeze_panes = "A2"


def _sheet_title(name: str, taken: set[str]) -> str:
    """Return a sheet name for ``name`` that Excel accepts and no other sheet has.

    ``taken`` holds the casefolded names given so far; the new one is added.
    """
    base = _SHEET_FORBIDDEN.sub("_", name)[:_SHEET_MAX_LENGTH].strip("'") or "_"
    title, number = base, 1
    while title.casefold() in taken:
        number += 1
        suffix = f" ({number})"
        title = base[: _SHEET_MAX_LENGTH - len(suffix)] + suffix
    taken.add(title.casefold())
    return title
