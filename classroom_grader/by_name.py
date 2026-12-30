"""Points of the students in an export, found by their names in a grading sheet."""

import argparse
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError
from classroom_grader.registered import Registered, name_words, pick_unique
from classroom_grader.table import printable

# The largest number that a spreadsheet cell holds, and a smallest above 0 that
# it still holds after openpyxl has written it with 16 digits.
_LARGEST_NUMBER = Decimal("9.99999999999999e307")
_SMALLEST_NUMBER = Decimal("1e-307")


@dataclass
class ListedStudent:
    """A student of an export, such as a quiz's results, and their points.

    ``others`` gives why there are no points, and ``same_name`` marks a name
    that two students of the export share.
    """

    person: Registered
    points: Decimal | None = None
    others: list[str] = field(default_factory=list)
    same_name: bool = False


@dataclass(frozen=True)
class SheetPeople:
    """The rows of each user of a grading sheet, and the names of those named.

    ``without_user`` holds the rows with a Lastname or a Firstname but no user.
    """

    rows: dict[str, list[int]]
    people: dict[str, Registered]
    without_user: list[int]

    def unnamed(self) -> list[str]:
        """Return the users without both a Lastname and a Firstname."""
        return [user for user in self.rows if user not in self.people]


def sheet_people(sheet: Worksheet, columns: tuple[int, int, int]) -> SheetPeople:
    """Return the users of ``sheet``, from its user, Lastname and Firstname columns.

    A user's name is that of their first row with both a Lastname and a
    Firstname; a name without one of them cannot be found in an export. A
    formula or an error such as #N/A is no user or name: the workbook keeps
    formulas, not what they show.
    """
    user_column, last, first = columns
    rows: dict[str, list[int]] = {}
    people: dict[str, Registered] = {}
    without_user: list[int] = []
    for row in range(2, sheet.max_row + 1):
        user, *name = (
            name_cell_text(sheet.cell(row, c)) for c in (user_column, last, first)
        )
        if not user:
            if any(name):
                without_user.append(row)
            continue
        rows.setdefault(user, []).append(row)
        if all(name) and user not in people:
            people[user] = Registered(*name)
    return SheetPeople(rows, people, without_user)


def name_cell_text(cell: Cell) -> str:
    """Return the text of a user or name cell; a formula or an error is none."""
    if cell.value is None or cell.data_type in ("f", "e"):
        return ""
    return str(cell.value).strip()


@dataclass(frozen=True)
class NameMatches:
    """The users of a sheet found among people by their names.

    ``matched`` gives the person each user clearly is; ``unclear`` the users
    whom several people fit, or whose person fits another user too; and
    ``fitting`` the people whose name fits some user's.
    """

    matched: dict[str, Registered]
    unclear: dict[str, list[Registered]]
    fitting: set[Registered]


def match_users(users: SheetPeople, people: Iterable[Registered]) -> NameMatches:
    """Return the person of ``people`` whose name fits each named user.

    A user matches when one person fits them and that person fits no other
    user; the other users with a fitting person are unclear.
    """
    people = list(people)
    fits = {
        user: [other for other in people if _same_person(person, other)]
        for user, person in users.people.items()
    }
    matched, unclear = pick_unique({user: fit for user, fit in fits.items() if fit})
    fitting = {person for fit in fits.values() for person in fit}
    return NameMatches(matched, unclear, fitting)


def fill_by_name(
    sheet: Worksheet,
    column: int,
    users: SheetPeople,
    students: list[ListedStudent],
    *,
    heading: str,
    source: str,
    without_points: str,
) -> None:
    """Write the points of ``students`` into ``column`` and print what happened.

    A student's points go to the user whose name fits theirs and no other
    name of the export, counting the students without points too. ``source``
    names the export in the report, such as "quiz", and ``without_points``
    heads the students who have no points in it.
    """
    points_of = {
        s.person: s.points for s in students if s.points is not None and not s.same_name
    }
    found = match_users(users, (s.person for s in students))
    written = {u: points_of[p] for u, p in found.matched.items() if p in points_of}
    replaced = []
    for user, points in written.items():
        for row in users.rows[user]:
            cell = sheet.cell(row, column)
            if cell.coordinate in sheet.merged_cells:
                raise GraderError(
                    f"{printable(sheet.title)}: {cell.coordinate} is part of merged "
                    "cells; unmerge them to have the points written there"
                )
            if cell.value not in (None, "") and read_number(str(cell.value)) != points:
                replaced.append(f"{user}: {cell.value} -> {points}")
            cell.value = points
    handled = written.keys() | found.unclear.keys()
    missing = [user for user in users.people if user not in handled]
    count = f"{len(written)} of {len(users.people)}"
    print(f"{printable(heading)}: points for {count} students")
    print_lists(
        [
            ("Points replaced", replaced),
            (f"No points from the {source}", missing),
            ("Unclear; not filled in", unclear_lines(found.unclear)),
            (
                f"In the {source}, not found in the spreadsheet",
                [
                    f"{first_and_last(person)}: {points}"
                    for person, points in points_of.items()
                    if person not in found.fitting
                ],
            ),
            (
                f"Two students of the same name in the {source}; not filled in",
                [first_and_last(s.person) for s in students if s.same_name],
            ),
            (
                without_points,
                [
                    f"{first_and_last(s.person)}: {', '.join(s.others)}"
                    for s in students
                    if s.points is None and not s.same_name
                ],
            ),
        ]
    )


def unclear_lines(unclear: dict[str, list[Registered]]) -> list[str]:
    """Return a line per unclear user, with the names that fit them."""
    return [
        f"{user}: {' / '.join(first_and_last(person) for person in people)}"
        for user, people in unclear.items()
    ]


def print_lists(lists: Iterable[tuple[str, list[str]]]) -> None:
    """Print each list that has lines under its title, indented below a heading."""
    for title, lines in lists:
        if lines:
            print(f"  {title}:")
            print("\n".join(f"    {printable(line)}" for line in lines))


def _same_person(name: Registered, other: Registered) -> bool:
    """Return whether the two names are one person's, as written in two places.

    The last names are the same and the names share a first name, accents and
    case ignored; a first name such as Anna-Liisa counts whole. One last name
    may also begin with the last of the other's first names, as when "Carol Ann
    De Vries" was split into the first names "Carol Ann De" and the last name
    "Vries".
    """
    return _last_name_fits(name, other) or _last_name_fits(other, name)


def _last_name_fits(name: Registered, other: Registered) -> bool:
    """Return whether ``other``'s last name is ``name``'s, maybe after first names.

    The first names of ``name`` that are not part of it share one with
    ``other``'s first names.
    """
    first, last = _first_names(name), name_words(name.last)
    other_last = name_words(other.last)
    needed = len(other_last) - len(last)  # words that first names give to it
    if not last or needed < 0 or other_last[needed:] != last:
        return False
    kept, moved = len(first), 0
    while moved < needed and kept > 1:
        kept -= 1
        moved += len(first[kept])
    words = [word for first_name in first[kept:] for word in first_name]
    if words != other_last[:needed]:
        return False
    return bool(set(_first_names(other)) & set(first[:kept]))


def _first_names(person: Registered) -> list[tuple[str, ...]]:
    """Return the words of each of ``person``'s first names, Anna-Liisa as one.

    Spaces around a hyphen or dash do not split a name: Anna - Liisa is
    Anna-Liisa.
    """
    spaced = " ".join(person.first.split())
    joined = re.sub(r" ?[-\u2010-\u2015\u2212] ?", "-", spaced)
    names = (tuple(name_words(name)) for name in joined.split())
    return [name for name in names if name]


def read_number(text: str) -> Decimal | None:
    """Return the number in ``text``, such as 32,1 or 32.1.

    None for none, "-", or a number that no spreadsheet cell holds.
    """
    if "_" in text:  # Decimal would read 1_2 as 12
        return None
    try:
        number = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        return None
    return cell_number(number)


def positive_number(text: str) -> Decimal:
    """Return the number of an option such as ``--credits``, a number above 0."""
    number = read_number(text)
    if number is None or number <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number above 0")
    return number


def cell_number(number: Decimal) -> Decimal | None:
    """Return ``number`` if a spreadsheet cell holds it, otherwise None."""
    if not number.is_finite():
        return None
    size = number.copy_abs()  # abs() would overflow on numbers such as 1e1000000
    if size > _LARGEST_NUMBER or (size and size < _SMALLEST_NUMBER):
        return None
    return number


def first_and_last(person: Registered) -> str:
    """Return the first names and the last name of ``person``."""
    return f"{person.first} {person.last}"
