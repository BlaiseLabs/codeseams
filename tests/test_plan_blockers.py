"""Test that seams plan --check and seams apply list every blocker the mover would hit, in one run, moving nothing."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import pytest

from codeseams import cli
from codeseams.cli import run
from codeseams.moves.entry_points import published
from codeseams.exits import ExitCode
from codeseams.applying.move_dry_run import find_blockers
from codeseams.planning.plan_check import Module, check_plan
from codeseams.model_rules.settings import load_settings

PYPROJECT = '''[project]
name = "pkg"
version = "0.1"

[project.entry-points."pkg.plugins"]
adapter = "pkg.adapter:Adapter"
'''

# One file for each blocker the real use on two tools met, one apply run at a time.
FILES = {
    "pyproject.toml": PYPROJECT,
    "pkg/__init__.py": '"""The package."""\n\n\ndef _admin():\n    return "admin"\n\n\ndef main():\n    return _admin()\n',
    "tests/test_admin.py": ('"""Tests the admin command."""\n\nfrom unittest import mock\n\nimport pkg\n\n\n'
                            'def test_admin():\n    with mock.patch("pkg._admin", return_value="x"):\n'
                            '        assert pkg.main() == "x"\n'),
    "pkg/adapter.py": '"""The plugin adapter."""\n\n\nclass Adapter:\n    name = "adapter"\n',
    "pkg/process.py": ('"""Runs the process."""\n\n_home = None\n\n\ndef set_home(path):\n    global _home\n'
                       '    _home = path\n'),
    "pkg/loader.py": ('"""Loads plugins by name."""\n\nimport importlib\n\n\n'
                      'def load(name):\n    return importlib.import_module(name)\n'),
    "examples/first_run.py": '"""Shows a first run."""\n\n\ndef main():\n    print(__doc__)\n\n\nGREETING = "hello"\n',
    "pkg/render.py": '"""Renders posts."""\n\nNO_MENTIONS = {"parse": []}\n\n\ndef render(text):\n    return text\n',
    "pkg/board.py": '"""Shows the board."""\n\nNO_MENTIONS = {}\n\n\ndef board():\n    return []\n',
    "pkg/signing.py": '"""Signs requests."""\n\n\ndef sign(data):\n    return data\n',
    "demos/attacks.py": ('"""Shows an attack."""\n\nfrom pkg.signing import sign\n\n\n'
                         'def attack():\n    return sign(b"x")\n'),
}

MODULES = [
    ("cli_entry", "Runs the command line.", ["pkg/__init__.py::_admin", "pkg/__init__.py::main"]),
    ("plugin_adapter", "Holds the plugin adapter.", ["pkg/adapter.py::Adapter"]),
    ("home_paths", "Holds the home folder.", ["pkg/process.py::_home"]),
    ("process", "Runs the process.", ["pkg/process.py::set_home"]),
    ("loader", "Loads plugins by name.", ["pkg/loader.py::load"]),
    ("first_run_example", "Shows a first run.", ["examples/first_run.py::main"]),
    ("first_run", "Holds the greeting.", ["examples/first_run.py::GREETING"]),
    ("mentions", "Holds the mention rules.", ["pkg/render.py::NO_MENTIONS", "pkg/board.py::NO_MENTIONS"]),
    ("render", "Renders posts.", ["pkg/render.py::render"]),
    ("board", "Shows the board.", ["pkg/board.py::board"]),
    ("attack_demo", "Shows an attack on signing.", ["demos/attacks.py::attack", "pkg/signing.py::sign"]),
]

RUNTIME = ("pkg/loader.py line 7 imports a module by a name known only when it runs. If it never loads this "
           "project's own code, list the file in runtime_imports_checked in seams.toml.")


def _plan(modules: list[tuple[str, str, list[str]]]) -> str:
    """Return plan TOML for (name, purpose, members) triples."""
    parts = ["version = 1", "seed = 0"]
    for name, purpose, members in modules:
        listed = ", ".join(f'"{member}"' for member in members)
        parts.append(f'\n[[module]]\nname = "{name}"\npurpose = "{purpose}"\nmembers = [{listed}]')
    return "\n".join(parts) + "\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    """Write a small repository and return its root."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _files(root: Path) -> dict[str, bytes]:
    """Return every file under *root* with its bytes, leaving out git's own folder."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(root).parts}


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _scratch() -> set[str]:
    """Return the scratch folders the trial moves make in the temp folder."""
    return {path.name for path in Path(tempfile.gettempdir()).glob("seams-check-*")}


def _run(root: Path, monkeypatch, capsys, *arguments: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def test_check_lists_every_blocker_of_the_real_use_in_one_run(tmp_path: Path, monkeypatch, capsys) -> None:
    """The seven blockers that took the real use three and four apply runs all come out of one check."""
    root = _write(tmp_path, {**FILES, "seams.plan.toml": _plan(MODULES)})
    before, scratch = _files(root), _scratch()

    code, out, err = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND, out + err
    assert ("Module mentions has 2 definitions named NO_MENTIONS, in pkg/board.py and pkg/render.py, and one file "
            "cannot hold them. Put each in its own module, or rename one.") in out
    assert ("Module attack_demo mixes code from demos and pkg, which are separate top-level folders. Code in each is "
            "imported by its own name, so one new file cannot take the place of both. Split it into one module per "
            "folder.") in out
    assert ("Module cli_entry cannot move. tests/test_admin.py line 9 names _admin in the string 'pkg._admin'. Keep "
            "_admin in a module whose file is pkg/__init__.py, or change the string to name it on the new file "
            "pkg/cli_entry.py after the move.") in out
    assert ("Module plugin_adapter cannot move. pyproject.toml line 6 publishes Adapter as the entry point "
            "'pkg.adapter:Adapter', so moving it breaks every installed copy that loads it by that path. Keep Adapter "
            "in a module whose file is pkg/adapter.py. Pass --move-published-entry-points to rewrite the published "
            "path.") in out
    assert ("Module home_paths cannot move. pkg/process.py line 8 binds _home outside its definition, so the name "
            "cannot move without changing what that line does. Put _home in the same module as the code at that "
            "line.") in out
    assert ("Module first_run_example cannot move. examples/first_run.py line 5 reads __doc__, which would mean the "
            "new module after the move. Keep the code that reads it in a module whose file is "
            "examples/first_run.py.") in out
    assert f"Modules cli_entry, plugin_adapter, home_paths and first_run_example cannot move. {RUNTIME}" in out
    assert out[-1] == "The plan is not valid. It has 7 problems."
    assert _files(root) == before
    assert _scratch() == scratch


def test_every_blocker_names_its_file_line_and_change(tmp_path: Path) -> None:
    """Each blocker found by trial moves carries where it is and what to change, for the CLI and for JSON."""
    root = _write(tmp_path, FILES)
    modules = [Module(name, purpose, tuple(members)) for name, purpose, members in MODULES]
    unsure = check_plan(root, load_settings(root), modules).unsure_modules

    dry_run = find_blockers(root, modules, frozenset(unsure))

    assert unsure == {"mentions", "attack_demo"}
    assert dry_run.tried == dry_run.total == len(MODULES) - 2
    where = {(item.module, item.blocker.file, item.blocker.line) for item in dry_run.blocked}
    assert where == {
        ("cli_entry", "tests/test_admin.py", 9), ("cli_entry", "pkg/loader.py", 7),
        ("plugin_adapter", "pyproject.toml", 6), ("plugin_adapter", "pkg/loader.py", 7),
        ("home_paths", "pkg/process.py", 8), ("home_paths", "pkg/loader.py", 7),
        ("first_run_example", "examples/first_run.py", 5), ("first_run_example", "pkg/loader.py", 7),
    }
    assert all(item.blocker.change and item.as_json()["change"] for item in dry_run.blocked)


def test_a_checked_runtime_import_leaves_the_other_blockers(tmp_path: Path) -> None:
    """Listing the loader as checked, as the real use did, drops that blocker and keeps every other one."""
    root = _write(tmp_path, FILES)
    modules = [Module(name, purpose, tuple(members)) for name, purpose, members in MODULES]

    dry_run = find_blockers(root, modules, frozenset({"mentions", "attack_demo"}), frozenset({"pkg/loader.py"}))

    assert sorted(item.module for item in dry_run.blocked) == [
        "cli_entry", "first_run_example", "home_paths", "plugin_adapter"]


def test_apply_lists_every_blocker_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """seams apply tries every move before it changes anything, so one run lists all blockers and makes no branch."""
    root = _write(tmp_path, {**FILES, "seams.toml": '[proof]\ntest_command = "python -c pass"\n'})
    for command in (["init", "--quiet", "-b", "main"], ["add", "--all"],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "start"]):
        _git(root, *command)
    (root / "seams.plan.toml").write_text(_plan(MODULES), encoding="utf-8")
    before = _files(root)
    head = _git(root, "rev-parse", "HEAD")

    code, out, err = _run(root, monkeypatch, capsys, "apply")

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[-1] == "seams apply moved nothing."
    assert sum(line.startswith(("Module ", "Modules ")) for line in out) == 7
    assert any("pyproject.toml line 6 publishes Adapter" in line for line in out)
    assert _files(root) == before
    assert _git(root, "branch", "--list").split() == ["*", "main"]
    assert _git(root, "rev-parse", "HEAD") == head


def test_a_module_after_a_blocked_one_runs_on_the_code_as_it_was(tmp_path: Path, monkeypatch, capsys) -> None:
    """A blocked module is put back, and a later module that moves cleanly finds no blocker of its own."""
    files = {"app/a.py": '"""A."""\n\n\ndef one():\n    return __doc__\n\n\ndef two():\n    return 2\n',
             "app/b.py": '"""B."""\n\nfrom app.a import two\n\n\ndef three():\n    return two()\n'}
    plan = _plan([("first", "Holds one.", ["app/a.py::one"]), ("second", "Holds two.", ["app/a.py::two"]),
                  ("b", "Holds three.", ["app/b.py::three"])])
    root = _write(tmp_path, {**files, "seams.plan.toml": plan})

    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == [("Module first cannot move. app/a.py line 5 reads __doc__, which would mean the new module "
                    "after the move. Keep the code that reads it in a module whose file is app/a.py."),
                   "The plan is not valid. It has 1 problem."]


def test_a_clean_plan_still_says_it_is_valid(tmp_path: Path, monkeypatch, capsys) -> None:
    """When every trial move goes through, the check prints the one success line it always printed."""
    files = {"app/a.py": '"""A."""\n\n\ndef one():\n    return 1\n\n\ndef two():\n    return one()\n'}
    plan = _plan([("first", "Holds one.", ["app/a.py::one"]), ("a", "Holds two.", ["app/a.py::two"])])
    root = _write(tmp_path, {**files, "seams.plan.toml": plan})

    code, out, err = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.CLEAN
    assert out == ["The plan is valid. It places all 2 definitions once in 2 modules and adds no import cycle."]
    assert err == []


def test_plan_check_allows_published_entry_points_only_with_the_flag(tmp_path: Path, monkeypatch, capsys) -> None:
    """The opt-in check proves the same move apply will make, without changing the pyproject."""
    pyproject = '[project]\nname = "app"\nversion = "0"\n\n[project.scripts]\napp = "app.cli:main"\n'
    files = {"pyproject.toml": pyproject, "app/cli.py": '"""Runs."""\n\n\ndef main():\n    return 0\n'}
    plan = _plan([("command", "Runs.", ["app/cli.py::main"])])
    root = _write(tmp_path, {**files, "seams.plan.toml": plan})

    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert "--move-published-entry-points" in out[0]
    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check", "--move-published-entry-points")
    assert code is ExitCode.CLEAN
    assert "valid" in out[0]
    assert (root / "pyproject.toml").read_text(encoding="utf-8") == pyproject


def test_the_time_limit_names_the_untried_modules_and_all_moves_tries_them(tmp_path: Path, monkeypatch,
                                                                            capsys) -> None:
    """With no time left no trial starts and the check says so. --all-moves ignores the limit."""
    root = _write(tmp_path, {**FILES, "seams.plan.toml": _plan(MODULES)})
    monkeypatch.setattr(cli, "MOVE_SECONDS", 0.0)

    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[-2] == "The plan is not valid. It has 2 problems."
    assert out[-1] == ("Seams tried the moves of 0 of 9 modules within the 0-second limit. seams apply tries all "
                       "of them before it changes anything, and seams plan --check --all-moves tries them all now.")

    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check", "--all-moves")

    assert out[-1] == "The plan is not valid. It has 7 problems."


def test_a_string_split_in_two_still_counts_as_naming_a_moved_definition(tmp_path: Path, monkeypatch,
                                                                          capsys) -> None:
    """The quick filter that skips files reads joined strings, so 'app.a' ':one' is still caught."""
    files = {"app/a.py": '"""A."""\n\n\ndef one():\n    return 1\n',
             "app/load.py": '"""Loads."""\n\n\ndef target():\n    return ("app.a"\n            ":one")\n'}
    plan = _plan([("first", "Holds one.", ["app/a.py::one"]), ("load", "Loads.", ["app/load.py::target"])])
    root = _write(tmp_path, {**files, "seams.plan.toml": plan})

    code, out, _ = _run(root, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("Module first cannot move. app/load.py line 5 names one in the string 'app.a:one'.")


@pytest.mark.parametrize(("document", "expected"), [
    ({"project": {"scripts": {"run": "pkg.cli:main"}, "gui-scripts": {"ui": "pkg.ui:start"}}},
     ["pkg.cli:main", "pkg.ui:start"]),
    ({"project": {"entry-points": {"group": {"one": "pkg.plug:Plugin"}}}}, ["pkg.plug:Plugin"]),
    ({"tool": {"poetry": {"scripts": {"run": "pkg.cli:main", "other": {"callable": "pkg.cli:other"}},
                          "plugins": {"group": {"x": "pkg.x:X"}}}}},
     ["pkg.cli:main", "pkg.cli:other", "pkg.x:X"]),
    ({"project": {"name": "pkg"}}, []),
])
def test_published_entry_points_are_read_from_every_table(document: dict, expected: list[str]) -> None:
    """Scripts, GUI scripts, entry point groups and Poetry's scripts and plugins all count as published."""
    assert published(document) == expected


def test_modules_one_file_cannot_hold_fail_the_check_but_not_seams_plans_own(tmp_path: Path) -> None:
    """Same names and split folders fail seams plan --check. seams plan still writes such a plan, with a warning."""
    root = _write(tmp_path, FILES)
    modules = [Module(name, purpose, tuple(members)) for name, purpose, members in MODULES]

    result = check_plan(root, load_settings(root), modules)

    assert len(result.move_problems) == 2
    assert all(problem in result.problems for problem in result.move_problems)
    assert not set(result.move_problems) & set(result.code_problems())


def test_names_like_all_in_two_files_of_one_module_are_fine(tmp_path: Path) -> None:
    """__all__ stays in its own file, so two of them in one module is no clash."""
    files = {"app/a.py": '"""A."""\n\n__all__ = ["one"]\n\n\ndef one():\n    return 1\n',
             "app/b.py": '"""B."""\n\n__all__ = ["two"]\n\n\ndef two():\n    return 2\n'}
    root = _write(tmp_path, files)
    modules = [Module("both", "Holds both.", ("app/a.py::__all__", "app/a.py::one", "app/b.py::__all__",
                                              "app/b.py::two"))]

    assert check_plan(root, load_settings(root), modules).move_problems == []
