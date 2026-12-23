import json
import os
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

[assignments.Exercise-2]

[assignments.Exercise-6]
type = "group"
"""


@pytest.fixture
def spreadsheet(tmp_path):
    """A grading spreadsheet with a row per student; Bob's names are filled in.

    Next to it are the chat and an empty list of registered students.
    """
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
    (tmp_path / "registered students.csv").write_text("Sukunimi;Etunimet\n")
    return path


@pytest.fixture
def github_course(course, spreadsheet, monkeypatch):
    """The spreadsheet with more students, whose names GitHub gives.

    Returns the spreadsheet and a list of the GitHub API addresses asked for.
    Dora's names are filled in; Gina's commits include a grader's and one
    that GitHub does not link to an account; Lena's name is in her second
    exercise; kim's username cannot be a GitHub username.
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
        ("lena", None, None),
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
        "exercise-2-lena": [("lena", "Lena Lahti")],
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
        user = repo.split("-", 2)[2]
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


def test_names_from_the_chat_go_into_a_copy(spreadsheet, monkeypatch, capsys):
    output = spreadsheet.parent / "named.xlsx"
    chat = spreadsheet.parent / "chat.md"
    registered = str(spreadsheet.parent / "registered students.csv")
    # A file dropped into a terminal comes with its spaces escaped, or quoted.
    answer = f'"{registered}"' if os.name == "nt" else registered.replace(" ", "\\ ")
    questions = []
    monkeypatch.setattr("builtins.input", lambda q: questions.append(q) or answer)
    args = [
        *("names", str(spreadsheet), "--chat", str(chat), "--no-github"),
        *("--no-files", "--output", str(output)),
    ]
    assert cli.main(args) == 0
    assert questions == ["Registered students' CSV file or Excel workbook: "]
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 4 of 6 students\n"
        "No name in the chat or in the registration list:\n"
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
    registered = spreadsheet.parent / "registered students.csv"
    args = [
        *("names", str(spreadsheet), "--chat", str(chat)),
        *("--registered", str(registered), "--no-files", "--output", str(output)),
    ]
    assert cli.main(args) == 1
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 7 of 12 students\n"
        "No name in the chat, on GitHub or in the registration list:\n"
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
        "  gina: Gina Green (their commits in Exercise-1)\n"
        "  hank: Hank Holm (their GitHub profile)\n"
        "  lena: Lena Lahti (their commits in Exercise-2)\n"
        "Could not read GitHub:\n"
        "  jack: GitHub answered 403 for exercise-1-jack\n"
        "  kim/../users/kim: not a GitHub username; not looked up\n"
        f"Wrote {output}\n"
    )
    commits = f"{API_URL}/repos/IntroSDA-2026/exercise-{{}}-{{}}/commits?author={{}}"
    assert sorted(reads) == sorted(
        [
            f"{commits.format(exercise, user, user)}&per_page=100"
            for exercise, user in [
                *((1, user) for user in ("gina", "hank", "ivy", "jack", "lena")),
                *((2, user) for user in ("hank", "ivy", "lena")),
            ]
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
        ["lena", "Lahti", "Lena"],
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
    (tmp_path / "registered.csv").write_text(
        "SUKUNIMI;ETUNIMET\nBergmann;Bob\nHolm;Hank\nMiller;Katie\n"
        "De Vries;Ana Sofia\nVirta;Jaana\nVirta;Juho\nGreen;Gina\nLind;Oskar\n"
        "Tabb;Tom\tTim\nExample;Erin\n",
        encoding="utf-8",
    )
    # A chat name for Bob's filled-in row is kept out; Oskar stays a candidate.
    (tmp_path / "chat.md").write_text("Oskar Lind, bob\n", encoding="utf-8")
    output = tmp_path / "named.xlsx"
    args = [
        *("names", str(tmp_path / "grading.xlsx"), "--chat", str(tmp_path / "chat.md")),
        *("--registered", str(tmp_path / "registered.csv"), "--no-github"),
        *("--no-files", "--output", str(output)),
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


def pdf_with_text(text):
    """Return a one-page PDF that shows ``text``."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    pdf, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    trailer = b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
    return pdf + trailer % (len(objects) + 1, xref)


def test_files_give_the_registered_names_still_missing(
    course, github, monkeypatch, capsys
):
    (course / "grader.toml").write_text(SETTINGS, encoding="utf-8")
    monkeypatch.chdir(course)
    when = "2026-11-10T12:00:00+02:00"
    template = {"README.md": "# Exercise\n\nBy Emma Virta, the teacher\n"}
    work = github.create("exercise-1-xq1")
    (work / "report.pdf").write_bytes(pdf_with_text("Hank Holm and Bob Bergmann"))
    github.push("exercise-1-xq1", template, "xq1", when)
    notebook = {"cells": [{"cell_type": "markdown", "source": ["DE VRIES,\n", "Ana"]}]}
    files = {**template, "work.ipynb": json.dumps(notebook)}
    github.push("exercise-2-zz9", files, "zz9", when)
    files = {**template, "notes.md": "Gina Green and Oskar Lind\n"}
    github.push("exercise-1-pair7", files, "pair7", when)
    github.push("exercise-2-pair7", template, "pair7", when)
    files = {**template, "notes.md": "Thanks to Oskar Lind\n"}  # pair7 names him too
    github.push("exercise-1-solo3", files, "solo3", when)
    target = course.parent / "link-target.txt"  # a link whose target is a name
    target.write_text("Gina Green", encoding="utf-8")
    work = github.create("exercise-1-solo3")
    blob = github.git("hash-object", "-w", str(target), cwd=work).strip()
    github.git(
        "update-index", "--add", "--cacheinfo", f"120000,{blob},link.md", cwd=work
    )
    github.git("commit", "--quiet", "-m", "Add a link", cwd=work)
    github.git("push", "--quiet", "origin", "HEAD:main", cwd=work)
    # A clone made before, with the link as a file holding its target (as on
    # Windows) and grading notes that git does not track.
    clone = course / "submitted" / "solo3" / "Exercise-1"
    url = f"{github.root}/IntroSDA-2026/exercise-1-solo3.git"
    github.git("clone", "--quiet", "-c", "core.symlinks=false", url, str(clone))
    (clone / "grading-notes.md").write_text("Gina Green\n", encoding="utf-8")
    workbook = Workbook()
    workbook.active.title = "Grading"
    for row in [
        ("user", "Lastname", "Firstname"),
        ("bob", "Bergmann", "Bob"),
        ("xq1", None, None),
        ("zz9", None, None),
        ("pair7", None, None),
        ("solo3", None, None),
    ]:
        workbook.active.append(row)
    workbook.save(course / "grading.xlsx")
    registered = Workbook()
    for row in [
        ("Lastname", "Firstname"),
        ("Bergmann", "Bob"),
        ("Holm", "Hank"),
        ("De Vries", "Ana Sofia"),
        ("Green", "Gina"),
        ("Lind", "Oskar"),
    ]:
        registered.active.append(row)
    registered.save(course / "registered.xlsx")
    args = [
        *("names", "grading.xlsx", "--registered", "registered.xlsx"),
        *("--no-github", "--output", "named.xlsx"),
    ]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "Grading: filled in the names of 2 of 5 students\n"
        "No name in the registration list or in the students' files:\n"
        "  pair7\n"
        "  solo3\n"
        "Names from the students' files; check them:\n"
        "  xq1: Hank Holm (Exercise-1: report.pdf)\n"
        "  zz9: Ana Sofia De Vries (Exercise-2: work.ipynb)\n"
        "Several registered names in the students' files; not filled in:\n"
        "  pair7: Gina Green / Oskar Lind\n"
        "  solo3: Oskar Lind\n"
        "Repositories not searched:\n"
        "  xq1: Exercise-2: no repo\n"
        "  zz9: Exercise-1: no repo\n"
        "  solo3: Exercise-2: no repo\n"
        "Wrote named.xlsx\n"
    )
    sheet = load_workbook(course / "named.xlsx")["Grading"]
    assert [list(row) for row in sheet.iter_rows(min_row=3, values_only=True)] == [
        ["xq1", "Holm", "Hank"],
        ["zz9", "De Vries", "Ana Sofia"],
        ["pair7", None, None],
        ["solo3", None, None],
    ]
    assert (course / "submitted" / "xq1" / "Exercise-1" / "report.pdf").exists()


def test_name_letters_take_accents_off():
    assert name_letters("Ǿvreås-Ærø, Łukasz 2") == "ovreasaerolukasz"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("output exists", "named.xlsx exists already"),
        ("no Firstname", "has no column Firstname in its first row"),
        ("not a workbook", "is not an Excel workbook"),
        ("macro workbook", "is not an Excel workbook (.xlsx)"),
        ("no registered list", "grader names needs the registered students"),
        ("group assignment", "Exercise-6 is a group assignment"),
        ("no GitHub login", "grader names reads commits through the GitHub"),
        ("registered without names", "needs a last name column (lastname, last name"),
        ("no PDF reader", "reading the students' PDFs needs pypdf"),
    ],
)
def test_names_are_refused(github_course, monkeypatch, capsys, change, message):
    spreadsheet, reads = github_course
    output = spreadsheet.parent / "named.xlsx"
    registered = spreadsheet.parent / "registered students.csv"
    sources = ["--chat", str(spreadsheet.parent / "chat.md")]
    sources += ["--registered", str(registered)]
    if change == "no registered list":
        sources = ["--no-github", "--no-files"]
        monkeypatch.setattr("builtins.input", lambda question: "")
    elif change == "group assignment":
        sources += ["--github", "Exercise-6"]
    elif change == "no GitHub login":
        monkeypatch.delenv("GH_TOKEN")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        no_cli = [sys.executable, "-c", "raise SystemExit(1)"]
        monkeypatch.setattr("classroom_grader.github.GH_TOKEN_COMMAND", no_cli)
    elif change == "no PDF reader":
        sources += ["--no-github"]
        monkeypatch.setitem(sys.modules, "pypdf", None)
    elif change == "registered without names":
        workbook = Workbook()
        workbook.active.append(["Name", "Email"])
        workbook.save(spreadsheet.parent / "registered.xlsx")
        sources[-1] = str(spreadsheet.parent / "registered.xlsx")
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
