"""The names of the registered students, and the usernames they fit."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

from classroom_grader import GraderError
from classroom_grader.roster import cell_text, read_csv
from classroom_grader.sheet import column_numbers, open_workbook

# Header names, case ignored: the grading spreadsheet's, English, and Sisu's Finnish.
LAST_NAME_HEADERS = ("lastname", "last name", "surname", "sukunimi")
FIRST_NAME_HEADERS = ("firstname", "first name", "first names", "etunimet", "etunimi")
CSV_SUFFIXES = (".csv", ".tsv", ".txt")  # other files are read as Excel workbooks
# A username fits a name with a score of 0 to 1; the best fit is used when it
# scores at least MIN_SCORE and every other name at least MIN_GAP less.
MIN_SCORE = 0.85
MIN_GAP = 0.15
_MAX_PARTS = 8
_LETTERS = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "đ": "d"})


@dataclass(frozen=True)
class Registered:
    """A registered student: the last name and all first names."""

    last: str
    first: str


def read_registered(path: Path) -> list[Registered]:
    """Return the students in ``path``, a CSV file or an Excel workbook.

    The first row, of the first sheet in a workbook, names the columns. Rows
    without both names, or with control characters, are left out.
    """
    rows, where = read_table(path)
    last, first = person_columns(column_numbers(rows[0] if rows else ()), where)
    return [person for row in rows[1:] if (person := person_in_row(row, last, first))]


def read_table(path: Path) -> tuple[Sequence[Sequence[object]], str]:
    """Return the rows of ``path``, a CSV file or an Excel workbook's first sheet.

    Also return where the first row is, such as "x.csv: the first row", for
    messages about its column names.
    """
    if path.suffix.casefold() in CSV_SUFFIXES:
        return read_csv(path).rows, f"{path}: the first row"
    sheet = open_workbook(path).worksheets[0]
    where = f"{path}: the first row of the first sheet, {sheet.title},"
    return list(sheet.iter_rows(values_only=True)), where


def person_columns(header: Mapping[str, int], where: str) -> tuple[int, int]:
    """Return the numbers of the last and first name columns in ``header``.

    ``header`` gives the column numbers by casefolded name, and ``where``
    names the row for the error when one of the columns is missing.
    """
    last = next((header[h] for h in LAST_NAME_HEADERS if h in header), None)
    first = next((header[h] for h in FIRST_NAME_HEADERS if h in header), None)
    if last is None or first is None:
        raise GraderError(
            f"{where} needs a last name column ({', '.join(LAST_NAME_HEADERS)}) "
            f"and a first name column ({', '.join(FIRST_NAME_HEADERS)})"
        )
    return last, first


def person_in_row(row: Sequence[object], last: int, first: int) -> Registered | None:
    """Return the person named in the ``last`` and ``first`` columns of ``row``.

    The columns count from 1. None when a name is missing or has control
    characters.
    """
    raw = [cell_text(row, column - 1) for column in (last, first)]
    if any(unicodedata.category(char) == "Cc" for char in "".join(raw)):
        return None  # tabs, line breaks and other control characters
    last_name, first_name = (" ".join(value.split()) for value in raw)
    if last_name and first_name and f"{last_name}{first_name}".isprintable():
        return Registered(last_name, first_name)
    return None


def unlisted(
    people: Sequence[Registered], names: Iterable[tuple[str, str]]
) -> list[Registered]:
    """Return the ``people`` whose name is not among ``names``, (last, first) pairs.

    A name is the same when the last names match and one first name does,
    accents and case ignored.
    """
    listed = {
        (name_letters(last), name_letters(word))
        for last, first in names
        for word in first.split()
    }
    return [
        person
        for person in people
        if not any(
            (name_letters(person.last), name_letters(word)) in listed
            for word in person.first.split()
        )
    ]


def match_registered(
    usernames: Iterable[str], people: Sequence[Registered]
) -> tuple[dict[str, Registered], dict[str, list[Registered]]]:
    """Return the person each username clearly fits, and the unclear usernames.

    An unclear username fits several people equally well, or fits a person
    whom another username fits too; it is mapped to those people.
    """
    fits: dict[str, list[Registered]] = {}
    for username in usernames:
        scores = sorted(
            ((fit_score(username, person), i) for i, person in enumerate(people)),
            key=lambda pair: (-pair[0], pair[1]),  # equal fits in the list's order
        )
        if scores and scores[0][0] >= MIN_SCORE:
            fits[username] = [
                people[i] for score, i in scores if scores[0][0] - score < MIN_GAP
            ]
    return pick_unique(fits)


def pick_unique(
    fits: Mapping[str, Sequence[Registered]],
) -> tuple[dict[str, Registered], dict[str, list[Registered]]]:
    """Split the people that fit each username into matches and unclear ones.

    A username matches when one person fits it and that person fits no other
    username; the other usernames are unclear.
    """
    taken = Counter(person for people in fits.values() for person in set(people))
    matched, unclear = {}, {}
    for user, people in fits.items():
        if len(people) == 1 and taken[people[0]] == 1:
            matched[user] = people[0]
        else:
            unclear[user] = list(people)
    return matched, unclear


def names_in_text(text: str, people: Sequence[Registered]) -> list[Registered]:
    """Return the ``people`` whose names ``text`` gives, in their order.

    A name is given where the words of the last name follow each other next to
    one of the person's first names, before or after them, as in "Ana Sofia De
    Vries" or "De Vries, Ana"; accents and case are ignored.
    """
    words = name_words(text)
    positions: dict[str, list[int]] = {}
    for position, word in enumerate(words):
        positions.setdefault(word, []).append(position)
    found = []
    for person in people:
        last = name_words(person.last)
        first = set(name_words(person.first))
        if not last:
            continue
        for start in positions.get(last[0], []):
            end = start + len(last)
            if words[start:end] == last and (
                (start > 0 and words[start - 1] in first)
                or (end < len(words) and words[end] in first)
            ):
                found.append(person)
                break
    return found


def fit_score(username: str, person: Registered) -> float:
    """Return how well ``username`` fits ``person``'s name, from 0 to 1.

    The username's letters, accents and case ignored, are written as the
    starts of distinct name parts in any order (``hholm`` is H + Holm,
    ``katiemil`` Katie + Mil…), a lone initial counting half a letter; or
    they resemble a first name and the last name joined, as a mistyped
    username does.
    """
    user = name_letters(username)
    if not user:
        return 0.0
    first_names, last_name = person.first.split(), person.last
    parts = [name_letters(word) for word in re.split(r"[\s-]+", person.last)]
    parts = [name_letters(word) for word in first_names] + parts
    parts = tuple(part for part in parts if part)[:_MAX_PARTS]
    gain, letters_fitted = _prefix_fit(user, parts)
    score = gain / len(user) if letters_fitted >= 4 else 0.0
    if len(user) >= 5:
        first, last = name_letters(first_names[0]), name_letters(last_name)
        for joined in (first + last, last + first, first[:1] + last, last + first[:1]):
            score = max(score, SequenceMatcher(None, user, joined).ratio())
    return score


def name_words(text: str) -> list[str]:
    """Return the words of ``text``, letters a to z in lower case, accents off."""
    return re.findall("[a-z]+", _folded(text))


def name_letters(text: str) -> str:
    """Return the letters a to z of ``text`` in lower case, accents taken off."""
    return re.sub(r"[^a-z]", "", _folded(text))


def _folded(text: str) -> str:
    """Return ``text`` in lower case with the accents taken off its letters."""
    text = unicodedata.normalize("NFKD", text.casefold()).translate(_LETTERS)
    return "".join(char for char in text if not unicodedata.combining(char))


def _prefix_fit(user: str, parts: tuple[str, ...]) -> tuple[float, int]:
    """Return how well the starts of ``parts`` give ``user``'s letters.

    Each part gives at most one start, and the starts follow each other from
    the beginning of ``user``. Returns the letters given, a start of one
    letter counting half, and the letters given counted whole.
    """

    @cache
    def best(position: int, used: int) -> tuple[float, int]:
        result = (0.0, 0)
        for index, part in enumerate(parts):
            if used & (1 << index):
                continue
            length = 0
            while (
                length < len(part)
                and position + length < len(user)
                and part[length] == user[position + length]
            ):
                length += 1
            for taken in range(1, length + 1):
                gain, letters = best(position + taken, used | 1 << index)
                gain += taken if taken > 1 else 0.5
                result = max(result, (gain, letters + taken))
        return result

    return best(0, 0)
