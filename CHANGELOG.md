# Changelog

## Unreleased

The first version of `grader`, which replaces the scripts of
AaltoGIS/gradertools.

- `grader init` writes the course settings, `grader.toml`, a plain
  `nbgrader_config.py`, and a `.gitignore` for sharing the course folder as a
  private repository; settings are checked as a whole, with every problem
  reported by name.
- The roster CSV is read in the formats of earlier courses (comma, semicolon
  or tab; UTF-8 or Windows-1252) and as Classroom 50's `roster.csv`, without
  its staff rows; `--grader` and `--student` select students.
  `grader students` lists them and their local clones.
- `grader fetch` clones or updates the students' Classroom 50 repositories
  into `submitted/<user>/<Assignment>`, lists missing repositories and, with
  a deadline, late commits. The `classroom` setting (`grader init
  --classroom`) gives the repository names Classroom 50's form,
  `<classroom>-<assignment>-<username>`.
- `grader status` shows per student whether the feedback is committed and
  pushed, apart from notebook metadata changes and checkpoint files.
- `grader push` commits only the feedback files, places the commit on top of
  newer student commits, and pushes. Local commits that change any other
  file are refused unless `--extra-file` names it.
- `grader template` adds a grading template with each problem's maximum
  points, set per assignment in `grader.toml`, to the end of the students'
  READMEs; `grader push` skips and `grader status` flags a template that
  still has a line without points.
- `grader source` clones or updates the teacher's repository into `source/`
  and releases the notebooks at its top level with nbgrader; a repository
  without them, such as one with grading guidelines only, is only cloned or
  updated.
- Group assignments: the teams' repositories are found through the GitHub
  API and handled like students.
- `grader grading-sheet` writes a grading spreadsheet from the
  `[grading_sheet]` table in `grader.toml`, with a row per student, formulas
  for the totals and the grade, and a sheet of grade limits; `--assistant`
  splits the students between the assistants, in the spreadsheet and in the
  roster's `grader` column.
- `grader names` fills in the students' first and last names in a copy of a
  grading spreadsheet, starting from the list of registered students (a CSV
  file or an Excel workbook, asked for when `--registered` is left out;
  Sisu's Finnish column names work too), and lists the students without a
  name and the names to check. The names still missing come, in this order,
  from a chat in which the students gave their names and GitHub usernames
  (`--chat`, optional); from the author names of the students' own commits
  in their repositories of the individual assignments, else from their
  GitHub profiles (`--github` names the assignments, `--no-github` skips
  this); from the registered student whose name a username clearly fits,
  such as `HHolm77` for Hank Holm; and as a last resort from a registered
  name in the PDFs, notebooks and text files of the students' repositories,
  which are cloned or updated for this (`--files`, `--no-files`; PDFs are
  read with pypdf, a new dependency).
- `grader points` collects the points of the filled-in grading templates from
  the students' READMEs on GitHub into a new grading spreadsheet: each
  assignment's totals in its exercise column, what needs a look under
  `Comments / Requires Checking?`, and a sheet per assignment with each
  problem's points. The totals are formulas: a sheet's `Total` sums its
  problems, and the exercise columns take each student's `Total`, so points
  corrected by hand count everywhere. The individual assignments' sheets take
  each student's names from the first sheet in the same way.
- `grader quizzes` copies the grades of quiz exports, such as MyCourses' CSV
  files, into the quiz columns of a grading spreadsheet. The quiz takers are
  found by the students' names in the spreadsheet; each student's highest
  finished attempt counts, and the quiz takers and students that could not be
  matched are listed.
- `grader attendance` writes 0.5 points (`--session-points`) for each session
  that a student took, from the `Taken sessions` column of an attendance list
  export, into the `Extra points (attendance)` column of a grading
  spreadsheet; the students are found by name as in `grader quizzes`.
- `grader sisu` writes the grades of a grading spreadsheet's `Total grade`
  column into a CSV file for Sisu's upload of assessments, with each
  student's number from the course's student list exported from Sisu; the
  students are found by name as in `grader quizzes`, and the grade 0 is
  written only with `--with-failed`. Its report shows each student's
  username, name and grade, and `--with-names` adds the names and usernames
  to the file for checking it. CSV files in UTF-16, with a BOM, are read too.
- One grading environment for Introduction to Spatial Data Analysis and
  Sustainability GIS, a guide for course assistants in the README, a guide
  for teachers on setting up a course, and a checklist for a trial run before
  the course starts.
- An end-to-end test that runs the commands against repositories in a real
  GitHub organization, run by hand.
