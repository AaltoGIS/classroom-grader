"""``grader template``: add the grading template to the end of the students' READMEs."""

import argparse
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from pathlib import Path

from classroom_grader import GraderError, write_new
from classroom_grader.course import (
    add_repo_options,
    map_in_parallel,
    open_assignments,
    submission_folder,
)
from classroom_grader.git import GitError, run_git
from classroom_grader.repo import clone_problem, is_unfetched, leads_outside, repo_name
from classroom_grader.settings import (
    Assignment,
    GradingTemplate,
    Settings,
    template_heading,
)
from classroom_grader.table import state_counts

HELP = "Add the grading template to the end of each student's README."
STATES = ("added", "created", "already there", "not fetched", "refused", "failed")
# States listed by student under the counts.
_LISTED = ("not fetched", "refused", "failed")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
# Points written by hand; a comma may stand for the decimal point.
_POINTS = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass(frozen=True)
class TemplateResult:
    """What adding the template to one student's README did."""

    student: str
    state: str
    detail: str = ""


@dataclass(frozen=True)
class TemplatePoints:
    """The points written into a grading template, and what needs a look there.

    ``problems`` gives each problem's points, None when it has none. ``total``
    is the total written, else the sum when every problem has points.
    """

    problems: dict[str, Decimal | None]
    total: Decimal | None
    notes: tuple[str, ...]


@dataclass
class _PointsReader:
    """The lines of a template that are not filled or not found, and other notes."""

    unfilled: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def points(
        self, label: str, written: str | None, maximum: Decimal | None
    ) -> Decimal | None:
        """Return the points ``written`` on ``label``'s line; note what is wrong."""
        if written is None:
            self.missing.append(label)
        elif not written:
            self.unfilled.append(label)
        elif not _POINTS.fullmatch(written):
            self.notes.append(f"{label}: {written!r} is not a number")
        else:
            value = Decimal(written.replace(",", "."))
            if maximum is not None and value > maximum:
                self.notes.append(
                    f"{label}: {_number(value)} is more than {_number(maximum)}"
                )
            return value
        return None


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader template`` arguments."""
    add_repo_options(parser)


def run(args: argparse.Namespace) -> int:
    """Add the template to every selected student's README; 1 if any failed."""
    settings, selection = open_assignments(args)
    refuse_without_points(assignment for assignment, _ in selection)
    failed = False
    for assignment, names in selection:
        add_one = partial(add_template, settings, assignment)
        results = map_in_parallel(add_one, names, args.jobs)
        print(template_report(assignment, results))
        failed = failed or any(r.state in ("refused", "failed") for r in results)
    return 1 if failed else 0


def refuse_without_points(assignments: Iterable[Assignment]) -> None:
    """Raise ``GraderError`` naming the assignments without points in grader.toml."""
    if missing := [
        assignment.name for assignment in assignments if not assignment.points
    ]:
        raise GraderError(
            f"no points in grader.toml for {', '.join(missing)}; add them to the "
            'assignment\'s table, such as points = { "Problem 1" = 8 }'
        )


def add_template(
    settings: Settings, assignment: Assignment, name: str
) -> TemplateResult:
    """Append the grading template to ``name``'s first feedback file.

    A file that already has the template's first line is left alone, and a
    missing one is created. The template takes the file's line endings.
    """
    folder = submission_folder(settings, name, assignment)
    path = folder / settings.feedback_files[0]
    try:
        if (problem := leads_outside(folder, settings.root / "submitted")) is not None:
            return TemplateResult(name, "refused", problem)
        if is_unfetched(folder):
            return TemplateResult(name, "not fetched")
        repo = repo_name(assignment, name)
        if (problem := clone_problem(folder, settings.organization, repo)) is not None:
            return TemplateResult(name, "refused", problem)
        if link := _first_link(folder, settings.feedback_files[0]):
            return TemplateResult(name, "refused", f"{link} is a symbolic link")
        template = grading_template(settings, assignment)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            write_new(path, template.encode())
            return TemplateResult(name, "created")
        old = path.read_bytes()
        if template_heading(settings.grading_template.text) in _lines(old):
            return TemplateResult(name, "already there")
        gap = "" if not old else "\n" if old.endswith(b"\n") else "\n\n"
        newline = "\r\n" if b"\r\n" in old else "\n"
        added = (gap + template.replace("\r\n", "\n")).replace("\n", newline)
        with path.open("ab") as file:
            file.write(added.encode())
    except (GitError, OSError, GraderError) as error:
        return TemplateResult(name, "failed", str(error))
    except RuntimeError as error:  # a symlink loop on 3.11
        return TemplateResult(name, "failed", str(error))
    return TemplateResult(name, "added")


def _first_link(folder: Path, path: str) -> str | None:
    """Return the first part of ``path`` in ``folder`` that is a link, if any."""
    parts = path.split("/")
    for count in range(1, len(parts) + 1):
        if folder.joinpath(*parts[:count]).is_symlink():
            return "/".join(parts[:count])
    return None


def template_report(assignment: Assignment, results: list[TemplateResult]) -> str:
    """Return the counts of one assignment, and the students that need a look."""
    summary = state_counts(STATES, [r.state for r in results])
    lines = [f"{assignment.name}: {summary}"]
    lines.extend(
        f"  {r.student}: {r.state}{': ' + r.detail if r.detail else ''}"
        for r in results
        if r.state in _LISTED
    )
    return "\n".join(lines)


def grading_template(settings: Settings, assignment: Assignment) -> str:
    """Return the assignment's grading template, ending with a line break."""
    layout = settings.grading_template
    problems = "\n".join(
        _problem_line(layout, name, points)
        for name, points in assignment.points.items()
    )
    text = _fill(layout.text, _template_values(layout, assignment, problems))
    return text if text.endswith("\n") else text + "\n"


def unfilled_points(
    settings: Settings, assignment: Assignment, text: str | None
) -> list[str]:
    """Return the problems, and ``total``, still without points in a template.

    ``text`` is a feedback file's text; a problem or total line is unfilled
    while ``text`` holds it exactly as ``grader template`` wrote it.
    """
    if not assignment.points or text is None:
        return []
    present = {line.strip() for line in text.splitlines()}
    layout = settings.grading_template
    missing = [
        name
        for name, points in assignment.points.items()
        if _problem_line(layout, name, points).strip() in present
    ]
    if {line.strip() for line in _total_lines(layout, assignment)} & present:
        missing.append("total")
    return missing


def read_points(
    settings: Settings, assignment: Assignment, text: str
) -> TemplatePoints | None:
    """Return the points written into the last grading template in ``text``.

    None when ``text`` has no line equal to the template's heading. A problem's
    line is its template line with the points written in at one place after
    the problem's name; spaces and case do not count, and a comma may stand
    for the decimal point. A line still as the template wrote it is not filled.
    """
    layout = settings.grading_template
    lines = text.splitlines()
    heading = template_heading(layout.text)
    starts = [number for number, line in enumerate(lines) if line.strip() == heading]
    if not starts:
        return None
    section = lines[starts[-1] + 1 :]
    reader = _PointsReader()
    problems = {
        name: reader.points(
            name,
            _written_into(
                section,
                [_problem_line(layout, name, points)],
                _name_end(layout, name, points),
            ),
            _decimal(points),
        )
        for name, points in assignment.points.items()
    }
    total = None
    if total_lines := _total_lines(layout, assignment):
        total = reader.points("total", _written_into(section, total_lines, 0), None)
    notes = [
        f"{what}: {', '.join(labels)}"
        for what, labels in (
            ("not filled", reader.unfilled),
            ("not found", reader.missing),
        )
        if labels
    ]
    notes += reader.notes
    given = list(problems.values())
    if None not in given:
        added = sum(given, Decimal(0))
        if total is None:
            total = added
        elif total != added:
            notes.append(f"total {_number(total)} is not the sum {_number(added)}")
    elif total is not None:
        notes.append(f"total {_number(total)} without the points of every problem")
    return TemplatePoints(problems, total, tuple(notes))


def _written_into(section: list[str], lines: list[str], after: int) -> str | None:
    """Return what is written into one of the template ``lines`` in ``section``.

    A line of ``section`` has it when it is a template line with something
    written in at one place past its first ``after`` characters; the first such
    line counts. "" when lines are only still as the template wrote them, None
    when no line is either. Spaces and case do not count, also not in ``after``.
    """
    templates = [_squeeze(line) for line in lines]
    unfilled = False
    for text in map(_squeeze, section):
        for template in templates:
            start = len(os.path.commonprefix([text, template]))
            rest = template[start:]
            end = len(os.path.commonprefix([text[start:][::-1], rest[::-1]]))
            stop = len(text) - end
            if text == template:
                unfilled = True
            elif start > after and end == len(rest):
                return text[start:stop]
    return "" if unfilled else None


def _name_end(layout: GradingTemplate, name: str, points: int | float) -> int:
    """Return where ``name`` ends in its problem line, counted without spaces."""
    head = layout.problem[: layout.problem.index("{name}")]
    return len(_squeeze(_fill(head, {"points": _number(points)}) + name))


def _squeeze(text: str) -> str:
    """Return ``text`` without spaces, in a case that compares in any case."""
    return "".join(text.split()).casefold()


def _total_lines(layout: GradingTemplate, assignment: Assignment) -> list[str]:
    """Return the template's lines with the total, filled in as written."""
    values = _template_values(layout, assignment, "")
    return [
        _fill(line, values) for line in layout.text.splitlines() if "{total}" in line
    ]


def template_text(
    settings: Settings, folder: Path, revision: str | None = None
) -> str | None:
    """Return the text of the clone's first feedback file, the one with the template.

    With ``revision``, the file as committed there. None when there is no such
    file, or a link on disk leads to it.
    """
    path = settings.feedback_files[0]
    if revision is not None:
        tree = run_git(["ls-tree", "-r", "--name-only", "-z", revision], folder)
        if path not in tree.split("\0"):
            return None
        return run_git(["cat-file", "blob", f"{revision}:{path}"], folder)
    file = folder / path
    if _first_link(folder, path) or not file.is_file():
        return None
    return file.read_bytes().decode("utf-8", "replace")


def _problem_line(layout: GradingTemplate, name: str, points: int | float) -> str:
    """Return the template's line for one problem and its maximum points."""
    return _fill(layout.problem, {"name": name, "points": _number(points)})


def _template_values(
    layout: GradingTemplate, assignment: Assignment, problems: str
) -> dict[str, str]:
    """Return what the template text's placeholders stand for."""
    return {
        "problems": problems,
        "total": _number(sum(map(_decimal, assignment.points.values()))),
        "comment": assignment.comment or layout.comment,
    }


def _fill(text: str, values: dict[str, str]) -> str:
    """Replace the ``{name}`` placeholders of ``values`` in ``text``; keep others."""
    return _PLACEHOLDER.sub(lambda match: values.get(match[1], match[0]), text)


def _decimal(value: int | float) -> Decimal:
    """Return points as the decimal number written in ``grader.toml``."""
    return Decimal(value if isinstance(value, int) else repr(value))


def _number(value: int | float | Decimal) -> str:
    """Return points as written by hand: ``8``, ``7.5``, never rounded."""
    number = _decimal(value) if not isinstance(value, Decimal) else value
    if number == number.to_integral_value():
        return format(number.to_integral_value(), "f")
    return format(number.normalize(), "f")


def _lines(data: bytes) -> set[str]:
    """Return the lines of a file's contents, without surrounding spaces."""
    return {line.strip() for line in data.decode("utf-8", "replace").splitlines()}
