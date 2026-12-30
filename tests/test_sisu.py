import codecs
import csv
import io

import pytest
from openpyxl import Workbook, load_workbook

from classroom_grader import cli, sisu

# The column names of Sisu's student list of a course implementation.
SISU_HEADER = (
    "SUKUNIMI",
    "ETUNIMET",
    "OPISKELIJANUMERO",
    "ENSISIJAINEN SÄHKÖPOSTI",
    "ILMOITTAUTUMISEN TILA",
    "SIJOITETTU KIINTIÖÖN",
    "Luento, L01",
    "IT-harjoitus, A01",
    "ILMOITTAUTUMISAIKA",
    "OPISKELUOIKEUDEN TILA",
    "AKTIIVINEN VAIHE",
    "OPINTOJEN ALOITUSPÄIVÄ",
    "KOULUTUS",
    "KOULUTTAUTUMISMAHDOLLISUUS",
    "VAIHEEN 1 VALINTA",
    "VAIHEEN 1 TARKENTAVA VALINTA",
    "VAIHEEN 2 VALINTA",
    "VAIHEEN 2 TARKENTAVA VALINTA",
    "OPINTOPISTEET",
)
STUDENTS = [
    ("Anderson", "Alice Maria", "100001"),
    ("Bergmann", "Bob", "100002"),
    ("De Vries", "Carol Ann", "100003"),
    ("Example", "Erin", "100004"),
    ("Green", "Gina", "100005"),
    ("Green", "Gina", ""),  # another Gina, or the same one without a number
    ("Holm", "Hank", "=1+1"),
    ("Iso", "Ivan", "100008"),
    ("Jonsson", "Jan", "100009"),
    ("Koski", "Kai", "100010"),
    ("Lehtinen", "Liisa", "100011"),
    ("Nieminen", "Nina", "100012"),
    ("Ojala", "Olli", "100013"),
    ("Pekkala", "Petra", "100020"),
    ("Quist", "Quinn", "100020"),
]
COLUMNS = (
    "studentNumber;grade;credits;assessmentDate;comment;completionLanguage;"
    "transcriptInfo-fi;transcriptInfo-sv;transcriptInfo-en\r\n"
)


def write_students(path, header=SISU_HEADER, students=STUDENTS):
    """Write a student list as Sisu exports it: quoted cells, tabs, UTF-16."""
    text = io.StringIO()
    writer = csv.writer(text, delimiter="\t", quoting=csv.QUOTE_ALL)
    writer.writerow(header)
    for last, first, number in students:
        row = (last, first, number, "", "Hyväksytty", *[""] * len(header))
        writer.writerow(row[: len(header)])
    path.write_text(text.getvalue(), encoding="utf-16", newline="")


@pytest.fixture
def sisu_course(course, monkeypatch, cache_result):
    """A course folder with a grading spreadsheet and a student list from Sisu."""
    monkeypatch.chdir(course)
    workbook = Workbook()
    workbook.active.title = "Grading"
    for row in [
        ("user", "Lastname", "Firstname", "Total points", "Total grade"),
        ("alice", "Anderson", "Alice", 40, "=4"),
        ("bob", "Bergmann", "Bob", 10, 0),
        ("carol", "Vries", "Carol Ann De", 50, "5"),  # split as from a chat
        ("dave", None, None, 0, 0),
        ("erin", "Example", "Erin", 30, 3),
        ("erin2", "Example", "Erin", 30, 3),
        ("gina", "Green", "Gina", 30, 3),
        ("hank", "Holm", "Hank", 30, 3),
        ("ivan", "Iso", "Ivan", 30, "x"),
        ("jan", "Jonsson", "Jan", 0, '=""'),  # a formula with no result
        ("kai", "Koski", "Kai", 30, 2.5),
        ("mia", "Mäki", "Mia", 30, 3),
        ("nina", "Nieminen", "Nina", 30, 3),
        ("olli", "Ojala", "Olli", 30, 6),
        ("petra", "Pekkala", "Petra", 30, 3),
        ("quinn", "Quist", "Quinn", 30, 4),
    ]:
        workbook.active.append(row)
    workbook.save(course / "grading.xlsx")
    cache_result(course / "grading.xlsx", "E2", 4)  # as Excel saves it
    write_students(course / "students.csv")
    return course


def test_sisu_csv_has_the_grades_of_the_students_found(sisu_course, capsys):
    args = ["sisu", "grading.xlsx", "--students", "students.csv", "--credits", "5"]
    args += ["--language", "en", "--date", "2027-01-15", "--output", "grades.csv"]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == (
        "No full name in the spreadsheet, so not looked for in the student list:\n"
        "  dave (no name): 0\n"
        "students.csv: grades for 3 of 15 students\n"
        "  Grade 0; not written without --with-failed:\n"
        "    bob (Bob Bergmann): 0\n"
        "  No grade from 0 to 5 in the spreadsheet:\n"
        "    ivan (Ivan Iso): 'x'\n"
        "    jan (Jan Jonsson): empty\n"
        "    kai (Kai Koski): 2.5\n"
        "    olli (Olli Ojala): 6\n"
        "  Name not found in the student list:\n"
        "    mia (Mia Mäki): 3\n"
        "  In the student list, but its student number is unclear:\n"
        "    gina (Gina Green): 3\n"
        "    hank (Hank Holm): 3\n"
        "    petra (Petra Pekkala): 3\n"
        "    quinn (Quinn Quist): 4\n"
        "  Unclear; not written:\n"
        "    erin (Erin Example): 3; in the student list: Erin Example\n"
        "    erin2 (Erin Example): 3; in the student list: Erin Example\n"
        "  In the student list, not found in the spreadsheet:\n"
        "    Liisa Lehtinen\n"
        "  Two students of the same name in the student list; not written:\n"
        "    Gina Green\n"
        "  No student number in the student list:\n"
        "    Hank Holm: '=1+1'\n"
        "  One student number for several names in the student list; not written:\n"
        "    100020: Petra Pekkala / Quinn Quist\n"
        "Wrote grades.csv\n"
    )
    assert (sisu_course / "grades.csv").read_bytes().decode() == (
        f"{COLUMNS}100001;4;5;2027-01-15;;en;;;\r\n100003;5;5;2027-01-15;;en;;;\r\n"
        "100012;3;5;2027-01-15;;en;;;\r\n"
    )
    # --with-failed writes the grade 0 too, and --with-names the names.
    args = ["sisu", "grading.xlsx", "--students", "students.csv", "--with-failed"]
    args += ["--with-names"]
    args += ["--credits", "5.0", "--language", "fi", "--date", "16.1.2027"]
    assert cli.main([*args, "--output", "all.csv"]) == 0
    data = (sisu_course / "all.csv").read_bytes()
    assert data.startswith(codecs.BOM_UTF8)  # for Excel to read the names right
    assert data.decode("utf-8-sig").splitlines() == [
        f"{COLUMNS.strip()};lastName;firstNames;username",
        "100001;4;5;2027-01-16;;fi;;;;Anderson;Alice Maria;alice",
        "100002;0;5;2027-01-16;;fi;;;;Bergmann;Bob;bob",
        "100003;5;5;2027-01-16;;fi;;;;De Vries;Carol Ann;carol",
        "100012;3;5;2027-01-16;;fi;;;;Nieminen;Nina;nina",
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("no grade column", "has no column Total grade in its first row"),
        ("no student number column", "students.csv: the first row needs one student"),
        ("two last name columns", "students.csv: the first row needs one last name"),
        ("list not csv", "students.xlsx: give the student list as the CSV file"),
        ("two Lastname columns", "has the column Lastname 2 times"),
        ("username in two rows", "one username in several rows of Grading, rows 3, 18"),
        ("username 0 in two rows", "several rows of Grading, rows 18, 19"),
        ("name without username", "no username in rows 18, 19 of Grading, which"),
        ("username like a formula", "grades.csv: the name or username 'nina,"),
        ("grades not calculated", "the formulas of Grading have no saved results"),
        ("list cut off", "students.csv cannot be read as CSV: unexpected end of data"),
        ("row cut short", "students.csv: row 16 has 3 cells and the first row 19"),
        ("output exists", "grades.csv exists already"),
        ("output not csv", "grades.xlsx: Sisu takes a file whose name ends in .csv"),
        ("too large", "grades.csv: 215 bytes would be more than Sisu takes, 150"),
        ("credits 0", "argument --credits: '0' is not a number above 0"),
        ("no such date", "argument --date: '2027-02-30' is not a date such as"),
    ],
)
def test_sisu_is_refused(
    sisu_course, capsys, monkeypatch, cache_result, change, message
):
    args = ["sisu", "grading.xlsx", "--students", "students.csv", "--language", "en"]
    args += ["--output", "grades.xlsx" if change == "output not csv" else "grades.csv"]
    args += ["--credits", "0" if change == "credits 0" else "5"]
    args += ["--date", "2027-02-30" if change == "no such date" else "2027-01-15"]
    args += ["--with-names"] if change == "username like a formula" else []
    if change in ("no grade column", "grades not calculated"):
        # Saved again as grader saves it: no formula keeps its result, while
        # the grades typed in keep their values.
        workbook = load_workbook(sisu_course / "grading.xlsx")
        if change == "no grade column":
            workbook.active["E1"] = None
        workbook.active["B3"] = "=1"
        workbook.save(sisu_course / "grading.xlsx")
        cache_result(sisu_course / "grading.xlsx", "B3", 1)  # a name, not a grade
    elif change == "no student number column":
        write_students(sisu_course / "students.csv", SISU_HEADER[:2])
    elif change == "two last name columns":
        header = (*SISU_HEADER[:3], "Last name")
        write_students(sisu_course / "students.csv", header)
    elif change == "list cut off":
        text = (sisu_course / "students.csv").read_text(encoding="utf-16")
        cut = text[: text.rindex('"Hyv') + 4]  # inside the last quoted cell
        (sisu_course / "students.csv").write_text(cut, encoding="utf-16")
    elif change == "row cut short":
        text = (sisu_course / "students.csv").read_text(encoding="utf-16")
        cut = text[: text.rindex('"100020"') + len('"100020"')]  # after a cell
        (sisu_course / "students.csv").write_text(cut, encoding="utf-16")
    elif change == "list not csv":
        args[3] = "students.xlsx"
    elif change.startswith(("username", "name")):
        workbook = load_workbook(sisu_course / "grading.xlsx")
        if change == "username in two rows":
            workbook.active.append(("BOB", None, None, 0, 1))  # bob in another case
        elif change == "username 0 in two rows":
            workbook.active.append((0, "Zeta", "Zoe", 0, 1))  # a number, as Excel
            workbook.active.append(("0", None, None, 0, 1))  # may keep it
        elif change == "username like a formula":
            # A control character and a full-width = after a comma.
            workbook.active["A14"] = "nina,\x81＝1"
        else:
            workbook.active.append((None, "Zeta", "Zoe", 0, 1))
            workbook.active.append(("#N/A", "Ylva", None, 0, 1))
        workbook.save(sisu_course / "grading.xlsx")
        cache_result(sisu_course / "grading.xlsx", "E2", 4)
    elif change == "two Lastname columns":
        workbook = load_workbook(sisu_course / "grading.xlsx")
        workbook.active["F1"] = "lastname"
        workbook.save(sisu_course / "grading.xlsx")
    elif change == "too large":
        monkeypatch.setattr(sisu, "SISU_MAX_BYTES", 150)
    elif change == "output exists":
        (sisu_course / "grades.csv").write_bytes(b"")
    if change in ("credits 0", "no such date"):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(args)
        assert exit_info.value.code == 2
    else:
        assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert change == "output exists" or not (sisu_course / "grades.csv").exists()
