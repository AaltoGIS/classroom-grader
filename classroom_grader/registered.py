"""The names of the registered students, and the usernames they fit."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

from openpyxl.worksheet.worksheet import Worksheet

from classroom_grader import GraderError
from classroom_grader.sheet import header_columns

# Header names, case ignored: the grading spreadsheet's, English, and Sisu's Finnish.
LAST_NAME_HEADERS = ("lastname", "last name", "surname", "sukunimi")
FIRST_NAME_HEADERS = ("firstname", "first name", "first names", "etunimet", "etunimi")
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


def registered_names(sheet: Worksheet, path: Path) -> list[Registered]:
    """Return the students in ``sheet``, whose first row names its columns.

    Rows without both names, or with control characters, are left out.
    """
    header = header_columns(sheet)
    last = next((header[h] for h in LAST_NAME_HEADERS if h in header), None)
    first = next((header[h] for h in FIRST_NAME_HEADERS if h in header), None)
    if last is None or first is None:
        raise GraderError(
            f"{path}: the first row of the first sheet, {sheet.title}, needs a "
            f"last name column ({', '.join(LAST_NAME_HEADERS)}) and a first "
            f"name column ({', '.join(FIRST_NAME_HEADERS)})"
        )
    people = []
    for row in sheet.iter_rows(min_row=2, values_only=True):
        raw = [str(row[column - 1] or "") for column in (last, first)]
        if any(unicodedata.category(char) == "Cc" for char in "".join(raw)):
            continue  # tabs, line breaks and other control characters
        last_name, first_name = (" ".join(value.split()) for value in raw)
        if last_name and first_name and f"{last_name}{first_name}".isprintable():
            people.append(Registered(last_name, first_name))
    return people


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
    matched: dict[str, Registered] = {}
    unclear: dict[str, list[Registered]] = {}
    for username in usernames:
        scores = sorted(
            ((fit_score(username, person), i) for i, person in enumerate(people)),
            key=lambda pair: (-pair[0], pair[1]),  # equal fits in the list's order
        )
        if not scores or scores[0][0] < MIN_SCORE:
            continue
        close = [people[i] for score, i in scores if scores[0][0] - score < MIN_GAP]
        if len(close) > 1:
            unclear[username] = close
        else:
            matched[username] = close[0]
    taken = Counter(matched.values())
    for username, person in list(matched.items()):
        if taken[person] > 1:
            unclear[username] = [matched.pop(username)]
    return matched, unclear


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


def name_letters(text: str) -> str:
    """Return the letters a to z of ``text`` in lower case, accents taken off."""
    text = unicodedata.normalize("NFKD", text.casefold()).translate(_LETTERS)
    return re.sub(r"[^a-z]", "", text)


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
