"""``grader names``: the students' names from a chat or GitHub into a spreadsheet."""

import argparse
import io
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.course import (
    add_course_option,
    add_jobs_option,
    course_settings,
    map_in_parallel,
    select_assignments,
)
from classroom_grader.github import (
    GitHubError,
    commit_author_names,
    profile_name,
    require_token,
)
from classroom_grader.repo import repo_name
from classroom_grader.roster import USERNAME, decode_text
from classroom_grader.settings import SHEET_FIRST_COLUMNS, Assignment, Settings
from classroom_grader.table import printable

HELP = "Fill in the students' names in a grading spreadsheet from a chat or GitHub."
NAME_COLUMNS = SHEET_FIRST_COLUMNS[:3]  # user, Lastname, Firstname
# A name and a GitHub username, such as "Emma Virta, emmav" or "Emma Virta (emmav)".
_NAME_LINE = re.compile(
    rf"(?P<name>.*?\S)(?P<gap>[\s,;:]+)[@(]?(?P<user>{USERNAME.pattern})\)?\.?"
)


@dataclass
class FilledNames:
    """What filling in the names did, per username of the spreadsheet."""

    students: int = 0
    filled: int = 0
    missing: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    long_names: list[str] = field(default_factory=list)


@dataclass
class GitHubName:
    """A student's full name on GitHub; ``source`` is "commits" or "GitHub profile"."""

    username: str
    name: str | None = None
    source: str = ""
    error: str = ""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader names`` arguments."""
    parser.add_argument(
        "spreadsheet",
        type=Path,
        help="grading spreadsheet whose first sheet has the columns user, "
        "Lastname and Firstname",
    )
    parser.add_argument(
        "--chat",
        type=Path,
        help='chat saved as text, with lines such as "Emma Virta, emmav"',
    )
    parser.add_argument(
        "--github",
        metavar="ASSIGNMENT",
        help="assignment in grader.toml whose repositories give the names still "
        "missing: the author name in the student's own commits, else the name "
        "in their GitHub profile",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )
    add_course_option(parser)
    add_jobs_option(parser)


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with the names from the chat and GitHub.

    The chat fills in first; GitHub fills in the names still missing. Return 1
    when GitHub could not be read for a student.
    """
    check_new_path(args.output)
    if args.chat is None and args.github is None:
        raise GraderError("grader names needs --chat, --github or both")
    not_xlsx = GraderError(f"{args.spreadsheet} is not an Excel workbook (.xlsx)")
    if args.spreadsheet.suffix.casefold() != ".xlsx":
        raise not_xlsx
    try:
        workbook = load_workbook(args.spreadsheet)
    except OSError:
        raise
    except Exception:  # openpyxl fails in many ways on a file of another kind
        raise not_xlsx from None
    if not workbook.worksheets:
        raise not_xlsx
    sheet = workbook.worksheets[0]
    columns = _name_columns(sheet, args.spreadsheet)
    users = _sheet_users(sheet, columns)
    github = _github_setup(args) if args.github else None
    names: dict[str, str] = {}
    unknown: list[str] = []
    if args.chat:
        chat, _ = decode_text(args.chat.read_bytes())
        names, unknown = names_in_chat(chat, users)
    found: list[GitHubName] = []
    if github:
        settings, assignment, token = github
        unnamed = [
            user
            for key, (user, named) in users.items()
            if not named and key not in names
        ]
        look_up = partial(name_on_github, settings, assignment, token=token)
        found = map_in_parallel(look_up, unnamed, args.jobs)
        names |= {f.username.casefold(): f.name for f in found if f.name}
    result = fill_names(sheet, columns, names)
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(
        f"{sheet.title}: filled in the names of {result.filled} of "
        f"{result.students} students"
    )
    sources = [
        s
        for s, used in (("in the chat", args.chat), ("on GitHub", args.github))
        if used
    ]
    for heading, lines in (
        (f"No name {' or '.join(sources)}", result.missing),
        ("Kept the names already in the spreadsheet", result.kept),
        ("Three or more words; check Firstname / Lastname", result.long_names),
        ("A name with a username that is not in the spreadsheet", unknown),
        (
            "Names from GitHub; check them",
            [f"{f.username}: {f.name} (their {f.source})" for f in found if f.name],
        ),
        (
            "Could not read GitHub",
            [f"{f.username}: {f.error}" for f in found if f.error],
        ),
    ):
        if lines:
            print(f"{heading}:")
            print("\n".join(f"  {printable(line)}" for line in lines))
    print(f"Wrote {args.output}")
    return 1 if any(f.error for f in found) else 0


def names_in_chat(
    text: str, usernames: Collection[str]
) -> tuple[dict[str, str], list[str]]:
    """Return the full names that ``text`` gives to ``usernames``, and other names.

    A line gives a name when it ends with a username after a name of two or
    more words, as in "Emma Virta, emmav" or "Emma Virta emmav"; a later line
    wins; a line with control characters gives none. ``usernames`` and the
    keys returned are casefolded. The list holds
    the lines of a name, a comma and a username that is not one of
    ``usernames``.
    """
    names: dict[str, str] = {}
    unknown: list[str] = []
    for line in text.splitlines():
        line = " ".join(line.split())  # also Slack's non-breaking spaces
        match = _NAME_LINE.fullmatch(line) if line.isprintable() else None
        if not match:
            continue
        name = full_name(match["name"].rstrip("-– "))
        if name is None:
            continue
        if match["user"].casefold() in usernames:
            names[match["user"].casefold()] = name
        elif "," in match["gap"] and "," not in match["name"]:
            unknown.append(line)
    return names, unknown


def name_on_github(
    settings: Settings, assignment: Assignment, username: str, *, token: str
) -> GitHubName:
    """Return ``username``'s full name from their repository of ``assignment``.

    The author name that their own commits give most often comes first, then
    the name in their GitHub profile; only a name of two or more words counts.
    A ``username`` that cannot be a GitHub username is not looked up.
    """
    if not USERNAME.fullmatch(username):
        return GitHubName(username, error="not a GitHub username; not looked up")
    repo = repo_name(assignment, username)
    try:
        try:
            authors = commit_author_names(settings.organization, repo, username, token)
        except GitHubError as error:
            if error.status not in (404, 409):  # no repository, an empty one
                raise
            authors = []
        if commit_names := [name for name in map(full_name, authors) if name]:
            # Counter keeps the first, newest, of names given equally often.
            name = Counter(commit_names).most_common(1)[0][0]
            return GitHubName(username, name, "commits")
        if name := full_name(profile_name(username, token) or ""):
            return GitHubName(username, name, "GitHub profile")
    except GraderError as error:
        return GitHubName(username, error=str(error))
    return GitHubName(username)


def full_name(text: str) -> str | None:
    """Return ``text`` with single spaces if it is a printable name of 2+ words."""
    words = text.split()
    name = " ".join(words)
    return name if len(words) >= 2 and name.isprintable() else None


def fill_names(
    sheet: Worksheet, columns: tuple[int, int, int], names: dict[str, str]
) -> FilledNames:
    """Fill in the names of ``sheet``'s users from ``names``; keep names there.

    ``columns`` are the numbers of the user, Lastname and Firstname columns.
    The last word of a name is the last name, the others the first name. A
    user is missing when ``names`` has no name for them and their row none.
    """
    user, last, first = columns
    result = FilledNames()
    for row in range(2, sheet.max_row + 1):
        username = str(sheet.cell(row, user).value or "").strip()
        if not username:
            continue
        result.students += 1
        name = names.get(username.casefold())
        cells = (sheet.cell(row, last), sheet.cell(row, first))
        named = any(cell.value not in (None, "") for cell in cells)
        if name is None:
            if not named:
                result.missing.append(username)
            continue
        *first_names, last_name = name.split()
        first_name = " ".join(first_names)
        if named:
            if tuple(cell.value for cell in cells) != (last_name, first_name):
                there = ", ".join(str(cell.value or "") for cell in cells)
                result.kept.append(f"{username}: {there} (the chat: {name})")
            continue
        for cell, value in zip(cells, (last_name, first_name), strict=True):
            cell.value = value
            cell.data_type = "s"  # a name starting with "=" stays text
        result.filled += 1
        if len(first_names) > 1:
            result.long_names.append(f"{username}: {first_name} / {last_name}")
    return result


def _sheet_users(
    sheet: Worksheet, columns: tuple[int, int, int]
) -> dict[str, tuple[str, bool]]:
    """Return ``sheet``'s usernames, casefolded, each as written and whether named.

    A username counts as named when one of its rows has a Lastname or Firstname.
    """
    user, last, first = columns
    users: dict[str, tuple[str, bool]] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        username = str(row[user - 1] or "").strip()
        if not username:
            continue
        named = any(row[c - 1] not in (None, "") for c in (last, first))
        written, was_named = users.get(username.casefold(), (username, False))
        users[username.casefold()] = (written, was_named or named)
    return users


def _github_setup(args: argparse.Namespace) -> tuple[Settings, Assignment, str]:
    """Return the course settings, the ``--github`` assignment and a GitHub token."""
    settings = course_settings(args)
    (assignment,) = select_assignments(settings, [args.github])
    if assignment.type == "group":
        raise GraderError(
            f"{assignment.name} is a group assignment; its repositories belong "
            "to teams, so their commits do not give a student's name"
        )
    return settings, assignment, require_token("grader names --github reads commits")


def _name_columns(sheet: Worksheet, path: Path) -> tuple[int, int, int]:
    """Return the numbers of the user, Lastname and Firstname columns of ``sheet``."""
    header = {
        str(cell.value).strip().casefold(): cell.column
        for cell in sheet[1]
        if cell.value is not None
    }
    if missing := [name for name in NAME_COLUMNS if name.casefold() not in header]:
        raise GraderError(
            f"{path}: the first sheet, {sheet.title}, has no column "
            f"{', '.join(missing)} in its first row"
        )
    user, last, first = (header[name.casefold()] for name in NAME_COLUMNS)
    return user, last, first
