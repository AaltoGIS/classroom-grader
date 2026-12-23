"""``grader points``: the points of the students' grading templates on GitHub."""

import argparse
import io
import os
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.utils.cell import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, write_new
from classroom_grader.course import (
    add_repo_options,
    course_settings,
    load_roster,
    map_in_parallel,
    select_assignments,
    select_owners,
)
from classroom_grader.github import GitHubError, file_text, github_token
from classroom_grader.repo import repo_name
from classroom_grader.settings import Assignment, Settings
from classroom_grader.sheet import BOLD_FONT
from classroom_grader.table import state_counts
from classroom_grader.template import (
    TemplatePoints,
    read_points,
    refuse_without_points,
)

HELP = "Collect the points of the students' grading templates on GitHub."
STATES = ("read", "to check", "no grading", "no repo", "failed")
TOTALS_SHEET = "Totals"
CHECK_WIDTH = 60
_SHEET_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")
_SHEET_MAX_LENGTH = 31


@dataclass(frozen=True)
class PointsResult:
    """The points in one student's README on GitHub, and what needs a look."""

    student: str
    state: str
    points: TemplatePoints | None = None
    check: str = ""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader points`` arguments."""
    add_repo_options(parser, "every assignment with points")
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )


def run(args: argparse.Namespace) -> int:
    """Write the points of the selected students to ``--output``.

    Return 1 when a README could not be read.
    """
    if os.path.lexists(args.output):
        raise GraderError(f"{args.output} exists already")
    if not args.output.parent.is_dir():
        raise GraderError(f"no folder {args.output.parent} for {args.output}")
    settings = course_settings(args)
    if not args.assignments:
        args.assignments = [
            name
            for name, assignment in settings.assignments.items()
            if assignment.points
        ]
        if not args.assignments:
            raise GraderError(
                "no assignment in grader.toml has points; add them to the "
                'assignments\' tables, such as points = { "Problem 1" = 8 }'
            )
    refuse_without_points(select_assignments(settings, args.assignments))
    token = github_token()
    if token is None:
        raise GraderError(
            "grader points reads the READMEs through the GitHub API, which needs "
            "a GitHub login: run gh auth login, or set GH_TOKEN"
        )
    roster = load_roster(settings.roster, settings.username_column)
    selection = select_owners(settings, roster, args)
    collected = []
    for assignment, names in selection:
        read_one = partial(read_student_points, settings, assignment, token=token)
        results = map_in_parallel(read_one, names, args.jobs)
        print(points_report(assignment, results))
        collected.append((assignment, results))
    graders = {s.username.casefold(): s.grader for s in roster.students}
    content = io.BytesIO()
    points_workbook(collected, graders).save(content)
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


def points_report(assignment: Assignment, results: list[PointsResult]) -> str:
    """Return the counts of one assignment, and the students that need a look."""
    summary = state_counts(STATES, [r.state for r in results])
    lines = [f"{assignment.name}: {summary}"]
    lines.extend(f"  {r.student}: {r.check}" for r in results if r.check)
    return "\n".join(lines)


def points_workbook(
    collected: list[tuple[Assignment, list[PointsResult]]],
    graders: dict[str, str | None],
) -> Workbook:
    """Return a sheet of the students' totals and a sheet per assignment.

    The totals have a column per individual assignment and a row per student,
    in the order read; the assignment sheets give each problem's points.
    ``graders`` maps casefolded usernames to their grader.
    """
    workbook = Workbook()
    workbook.remove(workbook.active)
    taken: set[str] = set()
    individual = [(a, results) for a, results in collected if a.type != "group"]
    if individual:
        sheet = workbook.create_sheet(_sheet_title(TOTALS_SHEET, taken))
        _append_row(
            sheet, ["user", "Examiner", *(a.name for a, _ in individual), "Check"]
        )
        by_student = [{r.student: r for r in results} for _, results in individual]
        for first in individual[0][1]:
            name = first.student
            found = [results[name] for results in by_student]
            check = [
                a.name
                for (a, _), r in zip(individual, found, strict=True)
                if r.state != "read"
            ]
            totals = [r.points.total if r.points else None for r in found]
            _append_row(
                sheet,
                [name, graders.get(name.casefold()), *totals, ", ".join(check) or None],
            )
        _style_header(sheet)
    for assignment, results in collected:
        sheet = workbook.create_sheet(_sheet_title(assignment.name, taken))
        group = assignment.type == "group"
        owner = ["team"] if group else ["user", "Examiner"]
        _append_row(sheet, [*owner, *assignment.points, "Total", "Check"])
        for r in results:
            who = (
                [r.student] if group else [r.student, graders.get(r.student.casefold())]
            )
            problems = r.points.problems if r.points else {}
            points = [problems.get(problem) for problem in assignment.points]
            total = r.points.total if r.points else None
            _append_row(sheet, [*who, *points, total, r.check or None])
        _style_header(sheet)
    return workbook


def _append_row(sheet: Worksheet, values: list[Any]) -> None:
    """Add a row of ``values``; text stays text, also when it starts with "="."""
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def _style_header(sheet: Worksheet) -> None:
    """Make the column names bold and keep them in view; widen the columns."""
    for cell in sheet[1]:
        cell.font = BOLD_FONT
        width = CHECK_WIDTH if cell.value == "Check" else max(len(cell.value) + 4, 10)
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
