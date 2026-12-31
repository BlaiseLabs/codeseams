"""Hold the bundled sample `seams models test` guesses on, one small app in a better and a worse layout."""

from __future__ import annotations

from dataclasses import dataclass, replace

from codeseams.scoring.score_sources import SourceFile

SAMPLES = ("python", "typescript")


@dataclass(frozen=True)
class Unit:
    """One job of the sample app, its file in the better layout and the grab-bag file holding it in the worse one."""

    better: str
    worse: str
    lines: int
    purpose: str


# A lending library app. In the better layout each job has its own file with a clear purpose. In the worse layout
# the same code sits in a few grab-bag files with vague purposes, the way a fast-grown repo often looks.
UNITS = (
    Unit("library/__init__.py", "library/__init__.py", 12, "Expose the lending library's public functions."),
    Unit("library/members/signup.py", "library/helpers.py", 88, "Register new members and check their contact details."),
    Unit("library/members/cards.py", "library/helpers.py", 64, "Issue, renew and cancel library cards."),
    Unit("library/catalog/search.py", "library/data.py", 120, "Search the catalogue by title, author or subject."),
    Unit("library/catalog/records.py", "library/data.py", 96, "Add, edit and remove book records in the catalogue."),
    Unit("library/catalog/isbn.py", "library/utils.py", 48, "Check and normalise ISBN book numbers."),
    Unit("library/loans/checkout.py", "library/core.py", 110, "Lend a book to a member and set its due date."),
    Unit("library/loans/returns.py", "library/core.py", 84, "Take a book back and mark it available again."),
    Unit("library/loans/renewals.py", "library/core.py", 70, "Extend a loan when nobody has reserved the book."),
    Unit("library/loans/holds.py", "library/core.py", 92, "Place, queue and cancel reservations on books."),
    Unit("library/fines/charges.py", "library/core.py", 76, "Work out late fees for overdue loans."),
    Unit("library/fines/payments.py", "library/helpers.py", 68, "Record fine payments and waivers."),
    Unit("library/notices/email.py", "library/helpers.py", 82, "Send reminder and overdue emails to members."),
    Unit("library/notices/templates.py", "library/utils.py", 58, "Fill in the wording of member notices."),
    Unit("library/reports/monthly.py", "library/manage.py", 104, "Build the monthly lending and fines report."),
    Unit("library/reports/export.py", "library/utils.py", 60, "Write reports out as CSV files."),
    Unit("library/storage/database.py", "library/data.py", 130, "Open the database and run queries."),
    Unit("library/storage/migrations.py", "library/data.py", 74, "Upgrade the database tables to the newest version."),
    Unit("library/config.py", "library/utils.py", 44, "Read the library's settings from the environment."),
    Unit("library/cli.py", "library/manage.py", 90, "Run library tasks from the command line."),
    Unit("tests/test_loans.py", "tests/test_all.py", 140, "Test lending, returns and renewals."),
    Unit("tests/test_fines.py", "tests/test_all.py", 96, "Test late fees and payments."),
)

WORSE_PURPOSES = {
    "library/__init__.py": "Expose the lending library's public functions.",
    "library/core.py": "Core library logic.",
    "library/helpers.py": "Helpers used across the app.",
    "library/utils.py": "Utility functions.",
    "library/data.py": "Data handling.",
    "library/manage.py": "Management commands.",
    "tests/test_all.py": "Tests.",
}

# Each question names the better-layout file whose code answers it.
QUESTIONS = (
    ("How does a new member get registered?", "library/members/signup.py"),
    ("Where is a new member's email address checked?", "library/members/signup.py"),
    ("How is a library card renewed when it runs out?", "library/members/cards.py"),
    ("How is a lost library card cancelled?", "library/members/cards.py"),
    ("How do I find every book by one author?", "library/catalog/search.py"),
    ("How does searching by subject work?", "library/catalog/search.py"),
    ("How are search results sorted?", "library/catalog/search.py"),
    ("How is a book removed from the catalogue?", "library/catalog/records.py"),
    ("How is a book number with dashes turned into the standard form?", "library/catalog/isbn.py"),
    ("What happens when a member borrows a book?", "library/loans/checkout.py"),
    ("How is the due date of a loan chosen?", "library/loans/checkout.py"),
    ("What stops a member borrowing more books than allowed?", "library/loans/checkout.py"),
    ("What happens when a borrowed book comes back?", "library/loans/returns.py"),
    ("How is a returned book made available to borrow again?", "library/loans/returns.py"),
    ("When can a member keep a book for longer?", "library/loans/renewals.py"),
    ("How does a member reserve a book that is out?", "library/loans/holds.py"),
    ("Who gets a reserved book when several people are waiting?", "library/loans/holds.py"),
    ("How is a reservation cancelled?", "library/loans/holds.py"),
    ("How much does a member pay for a book returned a week late?", "library/fines/charges.py"),
    ("Is there a cap on late fees?", "library/fines/charges.py"),
    ("How is a fine marked as paid?", "library/fines/payments.py"),
    ("How can staff cancel a member's fine?", "library/fines/payments.py"),
    ("How are overdue reminders sent?", "library/notices/email.py"),
    ("Where is the wording of the overdue letter?", "library/notices/templates.py"),
    ("How are the month's loan numbers added up?", "library/reports/monthly.py"),
    ("How is a report saved as a spreadsheet file?", "library/reports/export.py"),
    ("How does the app connect to its database?", "library/storage/database.py"),
    ("How are the tables upgraded after an update?", "library/storage/migrations.py"),
    ("Where does the app read its settings from?", "library/config.py"),
    ("How do I run the overdue check from the terminal?", "library/cli.py"),
)


@dataclass(frozen=True)
class Sample:
    """The two layouts of the sample and its questions, each with its answer file in both layouts."""

    language: str
    better: list[SourceFile]
    worse: list[SourceFile]
    questions: list[dict[str, str]]


def load_sample(language: str = "python", purpose_lines: bool = True) -> Sample:
    """Return the sample in Python or TypeScript paths. Without purpose lines the guesser sees paths alone."""
    if language not in SAMPLES:
        raise ValueError(f"there is no {language} sample")
    rename = _typescript_path if language == "typescript" else str
    better = [_file(rename(unit.better), unit.lines, unit.purpose) for unit in UNITS]
    worse = [_file(rename(path), lines, WORSE_PURPOSES[path]) for path, lines in _worse_sizes().items()]
    if not purpose_lines:
        better, worse = _bare(better), _bare(worse)
    homes = {unit.better: unit.worse for unit in UNITS}
    questions = [{"id": f"q{index}", "question": text, "better_file": rename(path), "worse_file": rename(homes[path])}
                 for index, (text, path) in enumerate(QUESTIONS, 1)]
    return Sample(language, sorted(better, key=_path), sorted(worse, key=_path), questions)


def _worse_sizes() -> dict[str, int]:
    """Add up the lines of the jobs each grab-bag file holds."""
    sizes: dict[str, int] = {}
    for unit in UNITS:
        sizes[unit.worse] = sizes.get(unit.worse, 0) + unit.lines
    return sizes


def _file(path: str, lines: int, purpose: str) -> SourceFile:
    """Make one listed file. The guesser sees only its path, line count and purpose."""
    return SourceFile(path, lines, purpose, (), "")


def _bare(files: list[SourceFile]) -> list[SourceFile]:
    """Drop the purposes, so the guess prompt lists paths alone."""
    return [replace(file, purpose="") for file in files]


def _path(file: SourceFile) -> str:
    return file.path


def _typescript_path(path: str) -> str:
    """Spell a sample path the way a TypeScript project would, `tests/test_x.py` as `test/x.test.ts`."""
    if path.startswith("tests/test_"):
        return "test/" + path.removeprefix("tests/test_").removesuffix(".py") + ".test.ts"
    path = "src/" + path.removeprefix("library/")
    if path.endswith("__init__.py"):
        return path.removesuffix("__init__.py") + "index.ts"
    return path.removesuffix(".py") + ".ts"
