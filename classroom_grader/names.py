"""``grader names``: the students' names from a chat into the grading spreadsheet."""

import argparse
import io
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError, check_new_path, write_new
from classroom_grader.roster import USERNAME, decode_text
from classroom_grader.settings import SHEET_FIRST_COLUMNS
from classroom_grader.table import printable

HELP = "Fill in the students' names in a grading spreadsheet from a chat."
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
        required=True,
        help='chat saved as text, with lines such as "Emma Virta, emmav"',
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="workbook to write; must not exist"
    )


def run(args: argparse.Namespace) -> int:
    """Write a copy of the spreadsheet with the names that the chat gives."""
    check_new_path(args.output)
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
    usernames = {
        str(value).strip().casefold()
        for (value,) in sheet.iter_rows(
            min_row=2, min_col=columns[0], max_col=columns[0], values_only=True
        )
        if value is not None
    }
    chat, _ = decode_text(args.chat.read_bytes())
    names, unknown = names_in_chat(chat, usernames)
    result = fill_names(sheet, columns, names)
    content = io.BytesIO()
    workbook.save(content)
    write_new(args.output, content.getvalue())
    print(
        f"{sheet.title}: filled in the names of {result.filled} of "
        f"{result.students} students"
    )
    for heading, lines in (
        ("No name in the chat", result.missing),
        ("Kept the names already in the spreadsheet", result.kept),
        ("Three or more words; check Firstname / Lastname", result.long_names),
        ("A name with a username that is not in the spreadsheet", unknown),
    ):
        if lines:
            print(f"{heading}:")
            print("\n".join(f"  {printable(line)}" for line in lines))
    print(f"Wrote {args.output}")
    return 0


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
        words = match["name"].rstrip("-– ").split()
        if len(words) < 2:
            continue
        if match["user"].casefold() in usernames:
            names[match["user"].casefold()] = " ".join(words)
        elif "," in match["gap"] and "," not in match["name"]:
            unknown.append(line)
    return names, unknown


def fill_names(
    sheet: Worksheet, columns: tuple[int, int, int], names: dict[str, str]
) -> FilledNames:
    """Fill in the names of ``sheet``'s users from ``names``; keep names there.

    ``columns`` are the numbers of the user, Lastname and Firstname columns.
    The last word of a name is the last name, the others the first name.
    """
    user, last, first = columns
    result = FilledNames()
    for row in range(2, sheet.max_row + 1):
        username = str(sheet.cell(row, user).value or "").strip()
        if not username:
            continue
        result.students += 1
        name = names.get(username.casefold())
        if name is None:
            result.missing.append(username)
            continue
        *first_names, last_name = name.split()
        first_name = " ".join(first_names)
        cells = (sheet.cell(row, last), sheet.cell(row, first))
        if any(cell.value not in (None, "") for cell in cells):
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
