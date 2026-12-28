import base64
import re
import sys

import pytest
from openpyxl import load_workbook

from classroom_grader import cli
from classroom_grader.github import API_URL, GitHubError

SETTINGS = """\
organization = "IntroSDA-2026"
roster = "roster.csv"

[assignments.Exercise-1]
points = { "Problem 1" = 8, "Problem 2" = 12 }

[assignments.Exercise-2]
points = { "=Task" = 5 }

[assignments.Exercise-3]

# A group assignment whose name the grading spreadsheet's limits have taken.
[assignments.Limits]
type = "group"
points = { Report = 10 }

[grading_sheet]
name = "Grading"
exercises = { Ex1 = 20, Ex2 = 5, Ex3 = 10 }
quizzes = ["Quiz1"]
quiz_max_points = 100
"""
API = f"{API_URL}/repos"
ROSTER = "user,grader\nalice,Emma\nbob,Emma\ncarol,Alvina\n"
EXERCISE_1 = """\
# Exercise 1

## Grading

**Points:**

- Problem 1: {}/8 points
- Problem 2: {}/12 points

**Total: {}/20 points**

Comments:

Good job!
"""


@pytest.fixture
def points_course(course, monkeypatch):
    """A course, and a list of the GitHub API addresses that reading it asks for.

    The READMEs are filled in differently; ``None`` stands for a repository
    without one.
    """
    (course / "grader.toml").write_text(SETTINGS, encoding="utf-8")
    (course / "roster.csv").write_text(ROSTER, encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "test-token")
    teams = ["group-1", "group-2"]
    monkeypatch.setattr("classroom_grader.course.team_names", lambda *_: teams)
    readmes = {
        "exercise-1-alice": EXERCISE_1.format(7, 12, 19),
        "exercise-1-bob": EXERCISE_1.format(5, "", ""),
        "exercise-1-carol": None,
        "exercise-2-alice": "## Grading\n- =Task: 4/5 points\n**Total: 4/5 points**",
        "exercise-2-carol": "# Exercise 2\n",
        "limits-group-1": "## Grading\n- Report: 9/10 points\n**Total: 9/10 points**",
    }
    reads = []

    def get_json(url, token):
        reads.append(url)
        assert token == "test-token"
        repo, _, rest = url.removeprefix(f"{API}/IntroSDA-2026/").partition("/")
        if repo == "limits-group-2":
            raise GitHubError("GitHub answered 403 Forbidden", 403)
        if repo in readmes and not rest:
            return {"name": repo}, None
        if repo in readmes and readmes[repo] is not None:
            assert rest == "contents/README.md"
            content = base64.b64encode(readmes[repo].encode()).decode()
            return {"type": "file", "encoding": "base64", "content": content}, None
        raise GitHubError("GitHub answered 404 Not Found", 404)

    monkeypatch.setattr("classroom_grader.github.get_json", get_json)
    return course, reads


def rows(sheet):
    """Return the values of a sheet's rows."""
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def lookup(title, column, row):
    """Return the formula for the cell in ``column`` of a user's row in ``title``."""
    values, users = (f"'{title}'!${c}$2:${c}$1048576" for c in (column, "A"))
    found = f"INDEX({values},MATCH($A{row},{users},0))"
    return f'=IFERROR(IF({found}="","",{found}),"")'


def test_points_go_into_the_grading_sheet_and_a_sheet_per_assignment(
    points_course, capsys
):
    course, _ = points_course
    output = course / "points.xlsx"
    args = ["points", "--output", str(output), "--course", str(course)]
    assert cli.main(args) == 1
    assert capsys.readouterr().out == (
        "Exercise-1 (Ex1): 1 read, 1 to check, 1 no grading\n"
        "  bob: not filled: Problem 2, total\n"
        "  carol: no README.md\n"
        "Exercise-2 (Ex2): 1 read, 1 no grading, 1 no repo\n"
        "  bob: no repo\n"
        "  carol: no grading\n"
        "Exercise-3 (Ex3): no points in grader.toml\n"
        "Limits: 1 read, 1 failed\n"
        "  group-2: failed: GitHub answered 403 Forbidden\n"
        f"Wrote {output}\n"
    )
    workbook = load_workbook(output)
    assert workbook.sheetnames == [
        "Grading",
        "Limits",
        "Exercise-1",
        "Exercise-2",
        "Limits (2)",
    ]
    # user, Examiner, Comments / Requires Checking?, Ex1, Ex2, Ex3, Exercises Total
    grading = [[r[0], *r[3:8], r[9]] for r in rows(workbook["Grading"])]
    assert grading == [
        [
            "user",
            "Examiner",
            "Comments / Requires Checking?",
            "Ex1",
            "Ex2",
            "Ex3",
            "Exercises Total",
        ],
        [
            "alice",
            "Emma",
            None,
            lookup("Exercise-1", "G", 2),
            lookup("Exercise-2", "F", 2),
            None,
            "=SUM(F2:H2)",
        ],
        [
            "bob",
            "Emma",
            "Exercise-1: not filled: Problem 2, total; Exercise-2: no repo",
            lookup("Exercise-1", "G", 3),
            lookup("Exercise-2", "F", 3),
            None,
            "=SUM(F3:H3)",
        ],
        [
            "carol",
            "Alvina",
            "Exercise-1: no README.md; Exercise-2: no grading",
            lookup("Exercise-1", "G", 4),
            lookup("Exercise-2", "F", 4),
            None,
            "=SUM(F4:H4)",
        ],
    ]
    # The names come from the grading sheet, by username.
    names = [[lookup("Grading", c, row) for c in "BC"] for row in (2, 3, 4)]
    assert rows(workbook["Exercise-1"]) == [
        ["user", "Lastname", "Firstname", "Examiner", "Problem 1", "Problem 2"]
        + ["Total", "Check"],
        ["alice", *names[0], "Emma", 7, 12, '=IF(COUNT(E2:F2)<2,"",SUM(E2:F2))', None],
        [
            "bob",
            *names[1],
            "Emma",
            5,
            None,
            '=IF(COUNT(E3:F3)<2,"",SUM(E3:F3))',
            "not filled: Problem 2, total",
        ],
        [
            "carol",
            *names[2],
            "Alvina",
            None,
            None,
            '=IF(COUNT(E4:F4)<2,"",SUM(E4:F4))',
            "no README.md",
        ],
    ]
    assert rows(workbook["Exercise-2"])[:2] == [
        ["user", "Lastname", "Firstname", "Examiner", "=Task", "Total", "Check"],
        ["alice", *names[0], "Emma", 4, '=IF(COUNT(E2:E2)<1,"",SUM(E2:E2))', None],
    ]
    assert workbook["Exercise-2"]["E1"].data_type == "s"
    assert rows(workbook["Limits (2)"]) == [
        ["team", "Report", "Total", "Check"],
        ["group-1", 9, '=IF(COUNT(B2:B2)<1,"",SUM(B2:B2))', None],
        [
            "group-2",
            None,
            '=IF(COUNT(B3:B3)<1,"",SUM(B3:B3))',
            "failed: GitHub answered 403 Forbidden",
        ],
    ]


@pytest.mark.parametrize(
    ("settings", "options", "message"),
    [
        (SETTINGS, ["Exercise-3"], "no points in grader.toml for Exercise-3"),
        (
            re.sub(r"(?m)^points = .*$", "", SETTINGS),
            [],
            "no assignment in grader.toml has points",
        ),
        (SETTINGS.split("[grading_sheet]")[0], [], "has no [grading_sheet] table"),
        (
            SETTINGS.replace(", Ex3 = 10", ""),
            [],
            "grader.toml has 3 (Exercise-1, Exercise-2, Exercise-3) for 2 columns",
        ),
        (SETTINGS, ["--output", "points.xlsx"], "points.xlsx exists already"),
        (SETTINGS, ["--output", "nowhere/points.xlsx"], "no folder nowhere"),
        (SETTINGS, [], "needs a GitHub login"),
    ],
)
def test_points_are_refused_before_reading_github(
    points_course, monkeypatch, capsys, settings, options, message
):
    course, reads = points_course
    (course / "grader.toml").write_text(settings, encoding="utf-8")
    (course / "points.xlsx").write_bytes(b"")
    monkeypatch.chdir(course)
    monkeypatch.delenv("GH_TOKEN")
    no_cli = [sys.executable, "-c", "raise SystemExit(1)"]
    monkeypatch.setattr("classroom_grader.github.GH_TOKEN_COMMAND", no_cli)
    assert cli.main(["points", "--output", "new.xlsx", *options]) == 1
    assert message in capsys.readouterr().err
    assert not (course / "new.xlsx").exists()
    assert reads == []
