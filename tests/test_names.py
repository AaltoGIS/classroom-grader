import sys
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from classroom_grader import cli
from classroom_grader.github import API_URL, GitHubError
from classroom_grader.registered import name_letters

CHAT = """\
emma.virta  [10:03 AM]
Alice Anderson aliceA
Bob B  [12:47 PM]
Thanks bob
Is Problem 2 about buildings only, bob?
Bob B  [12:49 PM]
Bob Bergman, bob
carol  [1:41 PM]
Carol Ann De Vries (carol-1)
dave  [2:16 PM]
Dave Dent, dave-typo
Frank\u00a0Foster @frank_fs.
Gina\x1b[2J Green, gina
erin  [4:42 PM]
=Erin Example, erin
"""
SETTINGS = """\
organization = "IntroSDA-2026"
roster = "student_info.csv"

[assignments.Exercise-1]

[assignments.Exercise-6]
type = "group"
"""


@pytest.fixture
def spreadsheet(tmp_path):
    """A grading spreadsheet with a row per student; Bob's names are filled in."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Grading"
    sheet.append(["user", "Lastname", "Firstname", "Examiner"])
    for user in ("alicea", "bob", "carol-1", "erin", "frank_fs", "gina"):
        sheet.append([user, None, None, "Emma"])
    sheet["B3"], sheet["C3"] = "Bergmann", "Bob"
    path = tmp_path / "grading.xlsx"
    workbook.save(path)
    (tmp_path / "chat.md").write_text(CHAT, encoding="utf-8")
    return path


@pytest.fixture
def github_course(course, spreadsheet, monkeypatch):
    """The spreadsheet with more students, whose names GitHub gives.

    Returns the spreadsheet and a list of the GitHub API addresses asked for.
    Dora's names are filled in; Gina's commits include a grader's and one
    that GitHub does not link to an account; the last user cannot be a GitHub
    username.
    """
    (course / "grader.toml").write_text(SETTINGS, encoding="utf-8")
    monkeypatch.chdir(course)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    workbook = load_workbook(spreadsheet)
    for user, last, first in [
        ("dora", "Doe", "Dora"),
        ("hank", None, None),
        ("ivy", None, None),
        ("jack", None, None),
        ("kim/../users/kim", None, None),
    ]:
        workbook.active.append([user, last, first, "Emma"])
    workbook.save(spreadsheet)
    commits = {
        "exercise-1-gina": [
            ("gina", "Gina G"),
            ("emma-grader", "Emma Virta"),
            (None, "Gina Old"),
            ("gina", "Gina Green"),
            ("GINA", "Gina  Green"),
        ],
        "exercise-1-ivy": 409,  # an empty repository
        "exercise-1-jack": 403,
    }
    profiles = {"hank": "Hank Holm", "ivy": "ivy"}
    reads = []

    def get_json(url, token):
        reads.append(url)
        assert token == "test-token"
        if url.startswith(f"{API_URL}/users/"):
            user = url.removeprefix(f"{API_URL}/users/")
            if user not in profiles:
                raise GitHubError("GitHub answered 404 Not Found", 404)
            return {"login": user, "name": profiles[user]}, None
        repo = url.removeprefix(f"{API_URL}/repos/IntroSDA-2026/").partition("/")[0]
        user = repo.removeprefix("exercise-1-")
        assert url.endswith(f"/commits?author={user}&per_page=100")
        answer = commits.get(repo, 404)
        if isinstance(answer, int):
            raise GitHubError(f"GitHub answered {answer} for {repo}", answer)
        return [
            {"author": login and {"login": login}, "commit": {"author": {"name": n}}}
            for login, n in answer
        ], None

    monkeypatch.setattr("classroom_grader.github.get_json", get_json)
    return spreadsheet, reads


def test_names_from_the_chat_go_into_a_copy(spreadsheet, capsys):
    output = spreadsheet.parent / "named.xlsx"
    chat = spreadsheet.parent / "chat.md"
    args = ["names", str(spreadsheet), "--chat", str(chat), "--output", str(output)]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 4 of 6 students\n"
        "No name in the chat:\n"
        "  gina\n"
        "Kept the names already in the spreadsheet:\n"
        "  bob: Bergmann, Bob (the chat: Bob Bergman)\n"
        "Three or more words; check Firstname / Lastname:\n"
        "  carol-1: Carol Ann De / Vries\n"
        "A name with a username that is not in the spreadsheet:\n"
        "  Dave Dent, dave-typo\n"
        f"Wrote {output}\n"
    )
    sheet = load_workbook(output)["Grading"]
    assert [list(row) for row in sheet.iter_rows(min_row=2, values_only=True)] == [
        ["alicea", "Anderson", "Alice", "Emma"],
        ["bob", "Bergmann", "Bob", "Emma"],
        ["carol-1", "Vries", "Carol Ann De", "Emma"],
        ["erin", "Example", "=Erin", "Emma"],
        ["frank_fs", "Foster", "Frank", "Emma"],
        ["gina", None, None, "Emma"],
    ]
    assert sheet["C5"].data_type == "s"
    assert load_workbook(spreadsheet)["Grading"]["B2"].value is None


def test_github_fills_in_the_names_still_missing(github_course, capsys):
    spreadsheet, reads = github_course
    output = spreadsheet.parent / "named.xlsx"
    chat = spreadsheet.parent / "chat.md"
    args = [
        *("names", str(spreadsheet), "--chat", str(chat)),
        *("--github", "exercise-1", "--output", str(output)),
    ]
    assert cli.main(args) == 1
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 6 of 11 students\n"
        "No name in the chat or on GitHub:\n"
        "  ivy\n"
        "  jack\n"
        "  kim/../users/kim\n"
        "Kept the names already in the spreadsheet:\n"
        "  bob: Bergmann, Bob (the chat: Bob Bergman)\n"
        "Three or more words; check Firstname / Lastname:\n"
        "  carol-1: Carol Ann De / Vries\n"
        "A name with a username that is not in the spreadsheet:\n"
        "  Dave Dent, dave-typo\n"
        "Names from GitHub; check them:\n"
        "  gina: Gina Green (their commits)\n"
        "  hank: Hank Holm (their GitHub profile)\n"
        "Could not read GitHub:\n"
        "  jack: GitHub answered 403 for exercise-1-jack\n"
        "  kim/../users/kim: not a GitHub username; not looked up\n"
        f"Wrote {output}\n"
    )
    commits = f"{API_URL}/repos/IntroSDA-2026/exercise-1-{{0}}/commits?author={{0}}"
    assert sorted(reads) == sorted(
        [
            f"{commits.format(user)}&per_page=100"
            for user in ("gina", "hank", "ivy", "jack")
        ]
        + [f"{API_URL}/users/{user}" for user in ("hank", "ivy")]
    )
    sheet = load_workbook(output)["Grading"]
    assert [list(row[:3]) for row in sheet.iter_rows(min_row=7, values_only=True)] == [
        ["gina", "Green", "Gina"],
        ["dora", "Doe", "Dora"],
        ["hank", "Holm", "Hank"],
        ["ivy", None, None],
        ["jack", None, None],
        ["kim/../users/kim", None, None],
    ]


def test_registered_names_fill_in_the_usernames_they_clearly_fit(tmp_path, capsys):
    workbook = Workbook()
    workbook.active.title = "Grading"
    workbook.active.append(["user", "Lastname", "Firstname"])
    for row in [
        ("bob", "Bergmann", "Bob"),
        ("bbergmann", None, None),  # fits only Bob, whose name is there already
        ("hholm77", None, None),
        ("katiemiler", None, None),
        ("Ana-DeVries", None, None),
        ("jvirta", None, None),
        ("be01", None, None),
        ("olin", None, None),
        ("tomtabb", None, None),  # Tom's row of the list has a tab
        ("gina", None, None),
        ("ginagreen", None, None),
    ]:
        workbook.active.append(row)
    workbook.save(tmp_path / "grading.xlsx")
    registered = Workbook()
    registered.active.append(["SUKUNIMI", "ETUNIMET"])
    for row in [
        ("Bergmann", "Bob"),
        ("Holm", "Hank"),
        ("Miller", "Katie"),
        ("De Vries", "Ana Sofia"),
        ("Virta", "Jaana"),
        ("Virta", "Juho"),
        ("Green", "Gina"),
        ("Lind", "Oskar"),
        ("Tabb", "Tom\tTim"),
        ("Example", "Erin"),
    ]:
        registered.active.append(row)
    registered.save(tmp_path / "registered.xlsx")
    # A chat name for Bob's filled-in row is kept out; Oskar stays a candidate.
    (tmp_path / "chat.md").write_text("Oskar Lind, bob\n", encoding="utf-8")
    output = tmp_path / "named.xlsx"
    args = [
        *("names", str(tmp_path / "grading.xlsx"), "--chat", str(tmp_path / "chat.md")),
        *("--registered", str(tmp_path / "registered.xlsx"), "--output", str(output)),
    ]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 4 of 11 students\n"
        "No name in the chat or in the registration list:\n"
        "  bbergmann\n"
        "  jvirta\n"
        "  be01\n"
        "  tomtabb\n"
        "  gina\n"
        "  ginagreen\n"
        "Kept the names already in the spreadsheet:\n"
        "  bob: Bergmann, Bob (the chat: Oskar Lind)\n"
        "Names from the registration list; check them:\n"
        "  hholm77: Hank Holm\n"
        "  katiemiler: Katie Miller\n"
        "  Ana-DeVries: Ana Sofia De Vries\n"
        "  olin: Oskar Lind\n"
        "Unclear in the registration list; not filled in:\n"
        "  jvirta: Jaana Virta / Juho Virta\n"
        "  gina: Gina Green\n"
        "  ginagreen: Gina Green\n"
        f"Wrote {output}\n"
    )
    sheet = load_workbook(output)["Grading"]
    assert [
        list(row) for row in sheet.iter_rows(min_row=4, max_row=6, values_only=True)
    ] == [
        ["hholm77", "Holm", "Hank"],
        ["katiemiler", "Miller", "Katie"],
        ["Ana-DeVries", "De Vries", "Ana Sofia"],
    ]


def test_name_letters_take_accents_off():
    assert name_letters("Ǿvreås-Ærø, Łukasz 2") == "ovreasaerolukasz"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("output exists", "named.xlsx exists already"),
        ("no Firstname", "has no column Firstname in its first row"),
        ("not a workbook", "is not an Excel workbook"),
        ("macro workbook", "is not an Excel workbook (.xlsx)"),
        ("no source", "grader names needs --chat, --github or --registered"),
        ("group assignment", "Exercise-6 is a group assignment"),
        ("no GitHub login", "grader names --github reads commits through the GitHub"),
        ("registered without names", "needs a last name column (lastname, last name"),
    ],
)
def test_names_are_refused(github_course, monkeypatch, capsys, change, message):
    spreadsheet, reads = github_course
    output = spreadsheet.parent / "named.xlsx"
    sources = ["--chat", str(spreadsheet.parent / "chat.md")]
    if change == "no source":
        sources = []
    elif change == "group assignment":
        sources += ["--github", "Exercise-6"]
    elif change == "no GitHub login":
        sources = ["--github", "Exercise-1"]
        monkeypatch.delenv("GH_TOKEN")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        no_cli = [sys.executable, "-c", "raise SystemExit(1)"]
        monkeypatch.setattr("classroom_grader.github.GH_TOKEN_COMMAND", no_cli)
    elif change == "registered without names":
        registered = Workbook()
        registered.active.append(["Name", "Email"])
        registered.save(spreadsheet.parent / "registered.xlsx")
        sources += ["--registered", str(spreadsheet.parent / "registered.xlsx")]
    elif change == "output exists":
        output.write_bytes(b"")
    elif change == "no Firstname":
        workbook = load_workbook(spreadsheet)
        workbook.active["C1"] = "First name"
        workbook.save(spreadsheet)
    elif change == "macro workbook":
        spreadsheet = spreadsheet.rename(spreadsheet.with_suffix(".xlsm"))
    else:
        with zipfile.ZipFile(spreadsheet, "w") as archive:
            archive.writestr("notes.txt", "not a workbook")
    args = ["names", str(spreadsheet), *sources, "--output", str(output)]
    assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert change == "output exists" or not output.exists()
    assert reads == []
