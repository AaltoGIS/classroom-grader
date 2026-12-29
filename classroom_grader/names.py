"""``grader names``: the students' names into a grading spreadsheet."""

import argparse
import io
import os
import re
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, ask_on_terminal, check_new_path, write_new
from classroom_grader.course import (
    add_course_option,
    add_jobs_option,
    course_settings,
    map_in_parallel,
    select_assignments,
    submission_folder,
)
from classroom_grader.documents import document_texts, require_pdf_reader
from classroom_grader.fetch import fetch_repo
from classroom_grader.github import (
    GitHubError,
    commit_author_names,
    profile_name,
    require_token,
)
from classroom_grader.registered import (
    Registered,
    match_registered,
    names_in_text,
    pick_unique,
    read_registered,
    unlisted,
)
from classroom_grader.repo import grader_identity, repo_name, tracked_files
from classroom_grader.roster import USERNAME, decode_text
from classroom_grader.settings import SHEET_FIRST_COLUMNS, Assignment, Settings
from classroom_grader.sheet import column_number, open_workbook
from classroom_grader.table import printable

HELP = (
    "Fill in the students' names in a grading spreadsheet from the registered "
    "students, a chat, GitHub and the students' files."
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
    """A student's full name on GitHub and its source.

    ``source`` is "GitHub profile" or names the commits, as in "commits in Exercise-1".
    """

    username: str
    name: str | None = None
    source: str = ""
    error: str = ""


@dataclass
class FileSearch:
    """The registered names in a student's files, each with where it was first seen."""

    username: str
    found: dict[Registered, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    failed: bool = False


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the ``grader names`` arguments."""
    parser.add_argument(
        "spreadsheet",
        type=Path,
        help="grading spreadsheet whose first sheet has the columns user, "
        "Lastname and Firstname",
    )
    parser.add_argument(
        "--registered",
        type=Path,
        metavar="FILE",
        help="registered students, a CSV file or Excel workbook with last and "
        "first name columns such as Sukunimi and Etunimet; asked for when left "
        "out",
    )
    parser.add_argument(
        "--chat",
        type=Path,
        help='chat saved as text, with lines such as "Emma Virta, emmav"; read first',
    )
    github = parser.add_mutually_exclusive_group()
    github.add_argument(
        "--github",
        action="append",
        metavar="ASSIGNMENT",
        help="assignment whose repositories give the names still missing by the "
        "author names in the student's own commits, else their GitHub profile; "
        "repeat for more; the default is every individual assignment in "
        "grader.toml",
    )
    github.add_argument("--no-github", action="store_true", help="skip GitHub")
    files = parser.add_mutually_exclusive_group()
    files.add_argument(
        "--files",
        action="append",
        metavar="ASSIGNMENT",
        help="assignment whose repositories are searched for a registered name, "
        "the last resort; they are cloned or updated as grader fetch does; "
        "repeat for more; the default is every individual assignment",
    )
    files.add_argument(
        "--no-files", action="store_true", help="skip the students' files"
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )
    add_course_option(parser)
    add_jobs_option(parser)


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with the names that the sources give.

    The chat fills in first, then GitHub, then the registration list by the
    usernames, then by the students' files, each the names still missing.
    Return 1 when GitHub or a repository could not be read for a student.
    """
    check_new_path(args.output)
    workbook = open_workbook(args.spreadsheet)
    sheet = workbook.worksheets[0]
    columns = sheet_name_columns(sheet, args.spreadsheet)
    settings = None if args.no_github and args.no_files else course_settings(args)
    github = None if args.no_github else _github_setup(args, settings)
    files = None if args.no_files else _files_setup(args, settings)
    users = _sheet_users(sheet, columns)
    full_names: dict[str, str] = {}
    unknown: list[str] = []
    if args.chat:
        chat, _ = decode_text(args.chat.read_bytes())
        full_names, unknown = names_in_chat(chat, users)
    people = read_registered(args.registered or _ask_registered())
    found: list[GitHubName] = []
    if github:
        assignments, token = github
        look_up = partial(name_on_github, settings, assignments, token=token)
        found = map_in_parallel(look_up, _unnamed(users, full_names), args.jobs)
        full_names |= {f.username.casefold(): f.name for f in found if f.name}
    names = {key: split_name(name) for key, name in full_names.items()}
    to_fill = [
        names[key] for key, (_, named) in users.items() if not named and key in names
    ]
    listed = [*_sheet_names(sheet, columns), *to_fill]
    matched, unclear = match_registered(
        _unnamed(users, names), unlisted(people, listed)
    )
    names |= {user.casefold(): (p.last, p.first) for user, p in matched.items()}
    in_files, unclear_in_files = {}, {}
    searches: dict[str, FileSearch] = {}
    if files:
        listed += [(p.last, p.first) for p in matched.values()]
        search = partial(
            search_files,
            settings,
            files,
            unlisted(people, listed),
            graders=grader_identity(settings.root),
        )
        for done in map_in_parallel(search, _unnamed(users, names), args.jobs):
            searches[done.username] = done
        in_files, unclear_in_files = pick_unique(
            {user: list(done.found) for user, done in searches.items() if done.found}
        )
        names |= {u.casefold(): (p.last, p.first) for u, p in in_files.items()}
    unclear = {user: fits for user, fits in unclear.items() if user not in in_files}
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
        (f"No name {_sources(args.chat, github, files)}", result.missing),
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
            "Names from the students' files; check them",
            [
                f"{user}: {p.first} {p.last} ({searches[user].found[p]})"
                for user, p in in_files.items()
            ],
        ),
        (
            "Several registered names in the students' files; not filled in",
            [
                f"{user}: {' / '.join(f'{p.first} {p.last}' for p in fits)}"
                for user, fits in unclear_in_files.items()
            ],
        ),
        (
            "Repositories not searched",
            [f"{user}: {x}" for user, done in searches.items() for x in done.problems],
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
    failed = any(f.error for f in found) or any(s.failed for s in searches.values())
    return 1 if failed else 0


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
    settings: Settings, assignments: list[Assignment], username: str, *, token: str
) -> GitHubName:
    """Return ``username``'s full name from their repositories of ``assignments``.

    The author name that their own commits give most often in the first
    repository that gives one comes first, then the name in their GitHub
    profile; only a name of two or more words counts. A ``username`` that
    cannot be a GitHub username is not looked up.
    """
    if not USERNAME.fullmatch(username):
        return GitHubName(username, error="not a GitHub username; not looked up")
    try:
        for assignment in assignments:
            repo = repo_name(assignment, username)
            try:
                authors = commit_author_names(
                    settings.organization, repo, username, token
                )
            except GitHubError as error:
                if error.status not in (404, 409):  # no repository, an empty one
                    raise
                authors = []
            if commit_names := [name for name in map(full_name, authors) if name]:
                # Counter keeps the first, newest, of names given equally often.
                name = Counter(commit_names).most_common(1)[0][0]
                return GitHubName(username, name, f"commits in {assignment.name}")
        if name := full_name(profile_name(username, token) or ""):
            return GitHubName(username, name, "GitHub profile")
    except GraderError as error:
        return GitHubName(username, error=str(error))
    return GitHubName(username)


def search_files(
    settings: Settings,
    assignments: list[Assignment],
    people: list[Registered],
    username: str,
    *,
    graders: set[str],
) -> FileSearch:
    """Look for ``people``'s names in ``username``'s repositories of ``assignments``.

    Each repository is first cloned or updated in its nbgrader folder, as
    ``grader fetch`` does; ``graders`` is the grader's git identity. Only the
    files git tracks are read, not what grading left in the folder.
    """
    result = FileSearch(username)
    if not USERNAME.fullmatch(username):
        result.problems.append("not a GitHub username; not searched")
        result.failed = True
        return result
    for assignment in assignments:
        fetched = fetch_repo(settings, assignment, username, graders=graders)
        if fetched.state in ("no repo", "empty", "refused", "failed"):
            detail = f": {fetched.detail}" if fetched.detail else ""
            result.problems.append(f"{assignment.name}: {fetched.state}{detail}")
            result.failed = result.failed or fetched.state in ("refused", "failed")
            continue
        folder = submission_folder(settings, username, assignment)
        for path, text in document_texts(folder, tracked_files(folder)):
            for person in names_in_text(text, people):
                result.found.setdefault(person, f"{assignment.name}: {path}")
    return result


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


def _sources(chat: object, github: object, files: object) -> str:
    """Return where the names were looked for, such as "in the chat or on GitHub"."""
    sources = [
        source
        for source, used in (
            ("in the chat", chat),
            ("on GitHub", github),
            ("in the registration list", True),
            ("in the students' files", files),
        )
        if used
    ]
    return " or ".join(
        [", ".join(sources[:-1]), sources[-1]] if sources[:-1] else sources
    )


def _ask_registered() -> Path:
    """Ask on the terminal for the registered students' file."""
    answer = ask_on_terminal("Registered students' CSV file or Excel workbook")
    if not answer:
        raise GraderError(
            "grader names needs the registered students: give their CSV file or "
            "Excel workbook, or --registered"
        )
    answer = answer.strip("'\"")
    if os.name != "nt":  # a file dropped into a terminal, as in My\ Course.csv
        answer = re.sub(r"\\(.)", r"\1", answer)
    return Path(answer).expanduser()


def _github_setup(
    args: argparse.Namespace, settings: Settings
) -> tuple[list[Assignment], str] | None:
    """Return the assignments whose commits give names, and a GitHub token."""
    assignments = _individual_assignments(settings, args.github)
    if not assignments:
        return None
    return assignments, require_token("grader names reads commits")


def _files_setup(args: argparse.Namespace, settings: Settings) -> list[Assignment]:
    """Return the assignments whose files give names; check that pypdf is there."""
    assignments = _individual_assignments(settings, args.files)
    if assignments:
        require_pdf_reader()
    return assignments


def _individual_assignments(
    settings: Settings, names: list[str] | None
) -> list[Assignment]:
    """Return the named assignments, else every individual one in grader.toml.

    A named group assignment is an error.
    """
    if names is None:
        return [a for a in settings.assignments.values() if a.type != "group"]
    assignments = select_assignments(settings, names)
    for assignment in assignments:
        if assignment.type == "group":
            raise GraderError(
                f"{assignment.name} is a group assignment; its repositories belong "
                "to teams, so they do not give a student's name"
            )
    return assignments


def sheet_name_columns(sheet: Worksheet, path: Path) -> tuple[int, int, int]:
    """Return the numbers of the user, Lastname and Firstname columns of ``sheet``.

    Each must be there once.
    """
    where = f"{path}: the first row of the first sheet, {sheet.title},"
    header = [cell.value for cell in sheet[1]]
    numbers = [column_number(header, name, where) for name in NAME_COLUMNS]
    if missing := [n for n, c in zip(NAME_COLUMNS, numbers, strict=True) if c is None]:
        raise GraderError(
            f"{path}: the first sheet, {sheet.title}, has no column "
            f"{', '.join(missing)} in its first row"
        )
    user, last, first = numbers
    return user, last, first
