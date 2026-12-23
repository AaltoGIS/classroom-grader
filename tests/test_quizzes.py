import pytest
from openpyxl import Workbook, load_workbook

from classroom_grader import cli

SETTINGS = """\
organization = "IntroSDA-2026"
roster = "student_info.csv"

[grading_sheet]
name = "Grading"
exercises = { Ex1 = 20 }
quizzes = ["Quiz1", "Quiz2"]
quiz_max_points = 100
"""
# As a quiz exports its results: a BOM, semicolons, CRLF and decimal commas.
QUIZ_1 = (
    "\ufeffLast name;First name;Email address;Status;Grade/50.0;Q. 1 /2.0\r\n"
    "Anderson;Alice Maria;alice@example.org;Finished;30,5;2\r\n"
    "Anderson;Alice Maria;alice@example.org;Finished;41;2\r\n"
    "Bergmann;Bob;bob@example.org;In progress;-;-\r\n"
    "Bergmann;Bob;bob@example.org;Finished;-;-\r\n"
    "De Vries;Carol Ann;carol@example.org;Finished;35;1\r\n"
    "Example;Erin;erin@example.org;Finished;20;1\r\n"
    "Foster;Frank;frank@example.org;Finished;12;1\r\n"
    "Green;Gina;gina@example.org;Finished;40;2\r\n"
    "Green;Gina;gina.g@example.org;Finished;10;0\r\n"
    "Holm;Hank;hank@example.org;Finished;20;2\r\n"
    "Overall average;;;;31,6;1,5\r\n"
)


@pytest.fixture
def quiz_course(course, monkeypatch):
    """A course with a grading spreadsheet and the first quiz's export."""
    (course / "grader.toml").write_text(SETTINGS, encoding="utf-8")
    monkeypatch.chdir(course)
    workbook = Workbook()
    workbook.active.title = "Grading"
    for row in [
        ("user", "Lastname", "Firstname", "Quiz1", "Quiz2"),
        ("alice", "Anderson", "Alice", None, None),
        ("bob", "Bergmann", "Bob", None, None),
        ("carol", "Vries", "Carol Ann De", 30, None),  # split as from a chat
        ("dave", None, None, None, None),
        ("erin", "Example", "Erin", None, None),
        ("erin2", "Example", "Erin", None, None),
        ("gina", "Green", "Gina", None, None),
        ("hank", "Holm", "Hank Olavi", None, None),
        ("ivy", None, "Ivy", None, None),
    ]:
        workbook.active.append(row)
    workbook.save(course / "grading.xlsx")
    (course / "quiz-1.csv").write_bytes(QUIZ_1.encode())
    return course


def test_quiz_points_go_into_their_columns(quiz_course, capsys):
    (quiz_course / "quiz-2.csv").write_text(
        "Last name,First name,Grade\nAnderson,Alice,9.5\n", encoding="utf-8"
    )
    args = [
        *("quizzes", "grading.xlsx", "--quiz", "Quiz1=quiz-1.csv"),
        *("--quiz", "quiz2=quiz-2.csv", "--output", "quizzes.xlsx"),
    ]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "No full name in the spreadsheet, so not looked for in the quizzes:\n"
        "  dave\n"
        "  ivy\n"
        "Quiz1, quiz-1.csv: points for 3 of 7 students\n"
        "  Points replaced:\n"
        "    carol: 30 -> 35\n"
        "  No points from the quiz:\n"
        "    bob\n"
        "    gina\n"
        "  Unclear; not filled in:\n"
        "    erin: Erin Example\n"
        "    erin2: Erin Example\n"
        "  In the quiz, not found in the spreadsheet:\n"
        "    Frank Foster: 12\n"
        "  Two students of the same name in the quiz; not filled in:\n"
        "    Gina Green\n"
        "  No finished attempt with a grade:\n"
        "    Bob Bergmann: In progress, no grade\n"
        "Quiz2, quiz-2.csv: points for 1 of 7 students\n"
        "  No points from the quiz:\n"
        "    bob\n"
        "    carol\n"
        "    erin\n"
        "    erin2\n"
        "    gina\n"
        "    hank\n"
        "Wrote quizzes.xlsx\n"
    )
    sheet = load_workbook(quiz_course / "quizzes.xlsx")["Grading"]
    assert [row[3:] for row in sheet.iter_rows(min_row=2, values_only=True)] == [
        (41, 9.5),
        (None, None),
        (35, None),
        (None, None),
        (None, None),
        (None, None),
        (None, None),
        (20, None),
        (None, None),
    ]
    assert load_workbook(quiz_course / "grading.xlsx")["Grading"]["D4"].value == 30


@pytest.mark.parametrize(
    ("change", "options", "message"),
    [
        ("", ["Quiz3=quiz-1.csv"], "Quiz3 is not a quiz column of [grading_sheet]"),
        ("", ["Quiz1"], "give a column and a file, as in Quiz1=quiz-1.csv"),
        ("", ["Quiz1=quiz-1.csv", "QUIZ1=quiz-1.csv"], "--quiz names Quiz1 twice"),
        ("no grading sheet", ["Quiz1=quiz-1.csv"], "has no [grading_sheet] table"),
        ("no grade column", ["Quiz1=quiz-1.csv"], "needs a grade column"),
        ("no Quiz2 column", ["Quiz2=quiz-1.csv"], "has no column Quiz2 in its first"),
        ("output exists", ["Quiz1=quiz-1.csv"], "quizzes.xlsx exists already"),
    ],
)
def test_quizzes_are_refused(quiz_course, capsys, change, options, message):
    if change == "no grading sheet":
        settings = SETTINGS.split("[grading_sheet]")[0]
        (quiz_course / "grader.toml").write_text(settings, encoding="utf-8")
    elif change == "no grade column":
        (quiz_course / "quiz-1.csv").write_text("Last name;First name;Points\n")
    elif change == "no Quiz2 column":
        workbook = load_workbook(quiz_course / "grading.xlsx")
        workbook.active["E1"] = None
        workbook.save(quiz_course / "grading.xlsx")
    elif change == "output exists":
        (quiz_course / "quizzes.xlsx").write_bytes(b"")
    args = ["quizzes", "grading.xlsx", "--output", "quizzes.xlsx"]
    for option in options:
        args += ["--quiz", option]
    assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert change == "output exists" or not (quiz_course / "quizzes.xlsx").exists()
