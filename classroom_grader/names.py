"""``grader names``: the students' names into a grading spreadsheet."""

import argparse
import io
import re
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from openpyxl import Workbook, load_workbook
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
from classroom_grader.registered import (
    match_registered,
    registered_names,
    unlisted,
)
from classroom_grader.repo import repo_name
from classroom_grader.roster import USERNAME, decode_text
from classroom_grader.settings import SHEET_FIRST_COLUMNS, Assignment, Settings
from classroom_grader.sheet import header_columns
from classroom_grader.table import printable

HELP = (
    "Fill in the students' names in a grading spreadsheet from a chat, GitHub or "
    "the registration list."
)
NAME_COLUMNS = SHEET_FIRST_COLUMNS[:3]  # user, Lastname, Firstname
# A name and a GitHub username, such as "Emma Virta, emmav" or "Emma Virta (emmav)".
_NAME_LINE = re.compile(
    rf"(?P<name>.*?\S)(?P<gap>[\s,;:]+)[@(]?(?P<user>{USERNAME.pattern})\)?\.?"
)


@dataclass
class FilledNames:
    """What filling in the names did, per username of the spreadsheet."""

    students: int = 0
    filled: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)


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
        "--registered",
        type=Path,
        metavar="SPREADSHEET",
        help="registered students, with last and first name columns such as "
        "Sukunimi and Etunimet; a name still missing comes from the student "
        "whose name the username clearly fits",
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )
    add_course_option(parser)
    add_jobs_option(parser)


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with the names that the sources give.

    The chat fills in first, then GitHub, then the registration list, each the
    names still missing. Return 1 when GitHub could not be read for a student.
    """
    check_new_path(args.output)
    if not (args.chat or args.github or args.registered):
        raise GraderError("grader names needs --chat, --github or --registered")
    workbook = _open_workbook(args.spreadsheet)
    sheet = workbook.worksheets[0]
    columns = _name_columns(sheet, args.spreadsheet)
    people = None
    if args.registered:
        registered = _open_workbook(args.registered).worksheets[0]
        people = registered_names(registered, args.registered)
    users = _sheet_users(sheet, columns)
    github = _github_setup(args) if args.github else None
    full_names: dict[str, str] = {}
    unknown: list[str] = []
    if args.chat:
        chat, _ = decode_text(args.chat.read_bytes())
        full_names, unknown = names_in_chat(chat, users)
    found: list[GitHubName] = []
    if github:
        settings, assignment, token = github
        look_up = partial(name_on_github, settings, assignment, token=token)
        found = map_in_parallel(look_up, _unnamed(users, full_names), args.jobs)
        full_names |= {f.username.casefold(): f.name for f in found if f.name}
    names = {key: split_name(name) for key, name in full_names.items()}
    matched, unclear = {}, {}
    if people is not None:
        to_fill = [
            names[key]
            for key, (_, named) in users.items()
            if not named and key in names
        ]
        listed = [*_sheet_names(sheet, columns), *to_fill]
        candidates = unlisted(people, listed)
        matched, unclear = match_registered(_unnamed(users, names), candidates)
        names |= {user.casefold(): (p.last, p.first) for user, p in matched.items()}
    result = fill_names(sheet, columns, names)
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(
        f"{sheet.title}: filled in the names of {len(result.filled)} of "
        f"{result.students} students"
    )
    long_names = []  # split here, unlike the registered names
    for user in result.filled:
        if user.casefold() in full_names:
            last, first = names[user.casefold()]
            if len(first.split()) > 1:
                long_names.append(f"{user}: {first} / {last}")
    for heading, lines in (
        (f"No name {_sources(args)}", result.missing),
        ("Kept the names already in the spreadsheet", result.kept),
        ("Three or more words; check Firstname / Lastname", long_names),
        ("A name with a username that is not in the spreadsheet", unknown),
        (
            "Names from GitHub; check them",
            [f"{f.username}: {f.name} (their {f.source})" for f in found if f.name],
        ),
        (
            "Names from the registration list; check them",
            [f"{user}: {p.first} {p.last}" for user, p in matched.items()],
        ),
        (
            "Unclear in the registration list; not filled in",
            [
                f"{user}: {' / '.join(f'{p.first} {p.last}' for p in fits)}"
                for user, fits in unclear.items()
            ],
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


def split_name(name: str) -> tuple[str, str]:
    """Return the last word of ``name``, the last name, and the other words."""
    *first_names, last_name = name.split()
    return last_name, " ".join(first_names)


def full_name(text: str) -> str | None:
    """Return ``text`` with single spaces if it is a printable name of 2+ words."""
    words = text.split()
    name = " ".join(words)
    return name if len(words) >= 2 and name.isprintable() else None


def fill_names(
    sheet: Worksheet,
    columns: tuple[int, int, int],
    names: Mapping[str, tuple[str, str]],
) -> FilledNames:
    """Fill in the (last, first) ``names`` of ``sheet``'s users; keep names there.

    ``columns`` are the numbers of the user, Lastname and Firstname columns. A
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
        last_name, first_name = name
        if named:
            if tuple(cell.value for cell in cells) != name:
                there = ", ".join(str(cell.value or "") for cell in cells)
                result.kept.append(
                    f"{username}: {there} (the chat: {first_name} {last_name})"
                )
            continue
        for cell, value in zip(cells, name, strict=True):
            cell.value = value
            cell.data_type = "s"  # a name starting with "=" stays text
        result.filled.append(username)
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


def _sheet_names(
    sheet: Worksheet, columns: tuple[int, int, int]
) -> list[tuple[str, str]]:
    """Return the (Lastname, Firstname) of ``sheet``'s rows that have a name."""
    _, last, first = columns
    names = []
    for row in sheet.iter_rows(min_row=2, values_only=True):
        name = tuple(str(row[column - 1] or "").strip() for column in (last, first))
        if any(name):
            names.append((name[0], name[1]))
    return names


def _unnamed(
    users: Mapping[str, tuple[str, bool]], names: Collection[str]
) -> list[str]:
    """Return the usernames of ``users`` without a name in a row or in ``names``."""
    return [
        user for key, (user, named) in users.items() if not named and key not in names
    ]


def _sources(args: argparse.Namespace) -> str:
    """Return where the names were looked for, such as "in the chat or on GitHub"."""
    sources = [
        source
        for source, used in (
            ("in the chat", args.chat),
            ("on GitHub", args.github),
            ("in the registration list", args.registered),
        )
        if used
    ]
    return " or ".join(
        [", ".join(sources[:-1]), sources[-1]] if sources[:-1] else sources
    )


def _open_workbook(path: Path) -> Workbook:
    """Load the Excel workbook ``path``, keeping its formulas."""
    not_xlsx = GraderError(f"{path} is not an Excel workbook (.xlsx)")
    if path.suffix.casefold() != ".xlsx":
        raise not_xlsx
    try:
        workbook = load_workbook(path)
    except OSError:
        raise
    except Exception:  # openpyxl fails in many ways on a file of another kind
        raise not_xlsx from None
    if not workbook.worksheets:
        raise not_xlsx
    return workbook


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
    header = header_columns(sheet)
    if missing := [name for name in NAME_COLUMNS if name.casefold() not in header]:
        raise GraderError(
            f"{path}: the first sheet, {sheet.title}, has no column "
            f"{', '.join(missing)} in its first row"
        )
    user, last, first = (header[name.casefold()] for name in NAME_COLUMNS)
    return user, last, first
