"""Test that seams apply moves Python code with a plain script on a new branch, one commit per module."""

from __future__ import annotations

import ast
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from own_source import source_files

import codeseams.applying.apply
import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode

ROOT = Path(__file__).parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "py_move"
PASSING_PROOF = '[proof]\ntest_command = "python -c pass"\n'
IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    """Give git an identity so commits work on any machine, and keep the user's git config out of the test."""
    for name, value in IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if apply loads a model or opens a socket."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("seams apply must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _repo(root: Path, files: dict[str, str] | Path, plan: str | Path) -> Path:
    """Make a git repository with one commit holding the files, and an uncommitted plan file next to them.

    A repository made from a dict gets a seams.toml with a test command that always passes, unless it has its own.
    """
    root.mkdir(parents=True, exist_ok=True)
    if isinstance(files, Path):
        shutil.copytree(files, root, dirs_exist_ok=True)
    else:
        files = {"seams.toml": PASSING_PROOF, **files}
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    text = plan.read_text(encoding="utf-8") if isinstance(plan, Path) else plan
    (root / "seams.plan.toml").write_text(text, encoding="utf-8")
    return root


def _fixture_repo(tmp_path: Path) -> Path:
    """Make a repository from the Python move fixture."""
    return _repo(tmp_path / "store", FIXTURE / "before", FIXTURE / "seams.plan.toml")


def _apply(root: Path, monkeypatch, capsys, *extra: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams apply in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(["apply", *extra])
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _tree(root: Path, revision: str) -> dict[str, bytes]:
    """Return every file in a commit with its bytes, leaving out git's own attributes file."""
    names = _git(root, "ls-tree", "-r", "--name-only", "-z", revision).split("\0")
    return {name: subprocess.run(["git", "show", f"{revision}:{name}"], cwd=root, capture_output=True,
                                 check=True).stdout
            for name in names if name and name != ".gitattributes"}


def _files(root: Path) -> dict[str, bytes]:
    """Return every file under *root* with its bytes, leaving out git's own folder and caches."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(root).parts
            and "__pycache__" not in path.parts and ".pytest_cache" not in path.parts}


def _state(root: Path) -> tuple[str, str, str, str, dict[str, bytes]]:
    """Return HEAD, the checked out branch, the branch list, the status and every file, to show nothing changed."""
    return (_git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
            _git(root, "branch", "--list"), _git(root, "status", "--porcelain", "--untracked-files=all"),
            _files(root))


def _scratch_folders() -> set[str]:
    """Return the scratch folders apply makes in the temp folder."""
    return {path.name for path in Path(tempfile.gettempdir()).glob("seams-apply-*")}


def _plan(*modules: tuple[str, str, list[str]]) -> str:
    """Return plan TOML for (name, purpose, members) triples."""
    parts = ["version = 1", "seed = 0"]
    for name, purpose, members in modules:
        listed = ", ".join(f'"{member}"' for member in members)
        parts.append(f'\n[[module]]\nname = "{name}"\npurpose = "{purpose}"\nmembers = [{listed}]')
    return "\n".join(parts) + "\n"


def test_apply_rewrites_published_entry_points_only_when_opted_in_and_undo_restores_them(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """The real Discord-style script and plugin paths move in one commit and undo restores their exact bytes."""
    pyproject = ('[project]\nname = "discord"\nversion = "0"\n\n[project.scripts]\ndiscord = "studio_discord:main"\n'
                 '\n[project.entry-points."studio.plugins"]\nadapter = "studio_discord.adapter:DiscordAdapter"\n')
    files = {
        "pyproject.toml": pyproject,
        "studio_discord/__init__.py": '"""Runs Discord."""\n\n\ndef main():\n    return 0\n',
        "studio_discord/adapter.py": '"""Adapts Discord."""\n\n\nclass DiscordAdapter:\n    pass\n',
    }
    plan = _plan(("command", "Runs Discord.", ["studio_discord/__init__.py::main"]),
                 ("bridge", "Adapts Discord.", ["studio_discord/adapter.py::DiscordAdapter"]))
    root = _repo(tmp_path / "discord", files, plan)
    original = (root / "pyproject.toml").read_bytes()

    code, out, _ = _apply(root, monkeypatch, capsys)
    assert code is ExitCode.PROBLEMS_FOUND
    assert "--move-published-entry-points" in "\n".join(out)

    code, _, _ = _apply(root, monkeypatch, capsys, "--move-published-entry-points")
    assert code is ExitCode.CLEAN
    published = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'discord = "studio_discord.command:main"' in published
    assert 'adapter = "studio_discord.bridge:DiscordAdapter"' in published

    monkeypatch.chdir(root)
    assert run(["undo"]) is ExitCode.CLEAN
    assert (root / "pyproject.toml").read_bytes() == original


# Criterion 1. No network, no model, zero model calls reported. Two runs give identical trees.

def test_apply_completes_with_no_model_and_no_network_and_reports_zero_calls(
    tmp_path: Path, monkeypatch, capsys, no_model_or_network,
) -> None:
    """With sockets refused and no model set, apply finishes and says it made no model call."""
    root = _fixture_repo(tmp_path)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert "Model calls: 0. Tokens: 0. Cost: 0." in out
    assert out[0].startswith("The plan is valid.")


def test_apply_json_reports_zero_model_use(tmp_path: Path, monkeypatch, capsys, no_model_or_network) -> None:
    """The JSON report is alone on stdout and its usage fields are all zero."""
    root = _fixture_repo(tmp_path)

    code, out, _ = _apply(root, monkeypatch, capsys, "--json")

    assert code is ExitCode.CLEAN
    report = json.loads("\n".join(out))
    assert report["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "tokens_estimated": False, "cost_usd": 0.0}
    assert [module["name"] for module in report["modules"]] == ["pricing", "search", "catalog", "report", "cli"]


def test_two_runs_on_the_same_repo_and_plan_give_identical_trees(tmp_path: Path) -> None:
    """Two separate processes with different hash seeds make branches with the same git tree hash."""
    root = _fixture_repo(tmp_path)
    trees = []
    for seed in ("1", "2"):
        environment = {**os.environ, **IDENTITY, "PYTHONHASHSEED": seed,
                       "PYTHONPATH": str(ROOT / "src"), "GIT_CONFIG_GLOBAL": os.devnull}
        completed = subprocess.run([sys.executable, "-m", "codeseams", "apply"], cwd=root, env=environment,
                                   capture_output=True, encoding="utf-8", check=False)
        assert completed.returncode == 0, completed.stderr
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
        trees.append(_git(root, "rev-parse", f"{branch}^{{tree}}").strip())
        _git(root, "switch", "--quiet", "main")

    assert trees[0] == trees[1]
    assert len(_git(root, "branch", "--list", "seams/apply-*").splitlines()) == 2


def test_apply_uses_a_local_identity_when_git_has_none(tmp_path: Path, monkeypatch, capsys) -> None:
    """A repository without configured identity still commits, and the output explains the fallback."""
    root = _fixture_repo(tmp_path)
    for name in IDENTITY:
        monkeypatch.delenv(name)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err
    assert "Git had no author identity. Seams committed as seams <seams@localhost>." in out
    assert _git(root, "log", "-1", "--format=%an <%ae>").strip() == "seams <seams@localhost>"


# Criterion 2. The branch starts at HEAD, the start branch is untouched, N modules give N commits.

def test_branch_starts_at_head_and_leaves_the_start_branch_as_it_was(tmp_path: Path, monkeypatch, capsys) -> None:
    """main still points at the start commit, and the new branch's first parent chain starts there."""
    root = _fixture_repo(tmp_path)
    start = _git(root, "rev-parse", "main").strip()
    start_tree = _tree(root, "main")

    code, out, _ = _apply(root, monkeypatch, capsys)

    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    assert code is ExitCode.CLEAN
    assert branch.startswith("seams/apply-")
    assert f"Made branch {branch} from main at {start[:7]}." in out
    assert _git(root, "rev-parse", "main").strip() == start
    assert _tree(root, "main") == start_tree
    assert _git(root, "merge-base", "main", branch).strip() == start
    assert _git(root, "status", "--porcelain").strip() == "?? seams.plan.toml"


def test_a_plan_with_n_modules_gives_n_commits_each_with_only_its_own_moves(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """Five modules give five commits. Each holds its moved code and the import rewrites it caused, nothing more.

    A module with nothing to move still gets its commit, an empty one, so commits and modules always match.
    """
    root = _fixture_repo(tmp_path)

    code, _, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    commits = _git(root, "rev-list", "--reverse", "main..HEAD").split()
    assert len(commits) == 5
    touched = [sorted(_git(root, "show", "--name-only", "--format=", commit).split()) for commit in commits]
    pricing_files = ["src/store/__init__.py", "src/store/catalog.py", "src/store/cli.py", "src/store/pricing.py",
                     "src/store/report.py", "tests/test_store.py"]
    search_files = ["src/store/__init__.py", "src/store/catalog.py", "src/store/cli.py", "src/store/search.py",
                    "src/store/text.py", "tests/test_store.py"]
    assert touched == [pricing_files, search_files, [], [], []]
    pricing = _git(root, "show", "--format=", commits[0], "--", "src/store/pricing.py")
    assert "class Item:" in pricing and "def find_item" not in pricing
    messages = [_git(root, "log", "-1", "--format=%B", commit) for commit in commits]
    assert messages[0].startswith("Move 3 definitions into pricing\n\nPrices items with tax.")
    assert messages[2].startswith("Module catalog needs no move")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    assert all(f"Seams-Apply: {branch}" in message for message in messages)


# Criterion 3. Comments and formatting kept, every import form rewritten, byte-identical to the expected tree.

def test_the_fixture_result_is_byte_identical_to_the_expected_tree(tmp_path: Path, monkeypatch, capsys) -> None:
    """The branch tip holds exactly the expected files, byte for byte, CRLF file included."""
    root = _fixture_repo(tmp_path)

    code, _, _ = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    expected = _files(FIXTURE / "expected")
    actual = _tree(root, "HEAD")
    assert sorted(actual) == sorted(expected)
    for name in expected:
        assert actual[name] == expected[name], name
    assert b"\r\n" in actual["src/store/text.py"] and b"\r\n" not in actual["src/store/search.py"]


def test_the_moved_code_behaves_as_before_and_old_imports_still_work(tmp_path: Path, monkeypatch, capsys) -> None:
    """The fixture's own tests pass after the move, and the old module paths still give the same objects."""
    root = _fixture_repo(tmp_path)
    code, _, _ = _apply(root, monkeypatch, capsys)
    assert code is ExitCode.CLEAN
    environment = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1"}

    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=root,
                           env=environment, capture_output=True, encoding="utf-8", check=False)
    old_paths = subprocess.run([sys.executable, "-c", (
        "import store.catalog as c, store.text as t, store.pricing as p, store.search as s\n"
        "from store.catalog import Item, TAX_RATE, find_item, parse_price\n"
        "assert (Item, TAX_RATE, parse_price) == (p.Item, p.TAX_RATE, p.parse_price)\n"
        "assert find_item is s.find_item and t.slug is s.slug and c.find_item is s.find_item\n"
    )], cwd=root, env=environment, capture_output=True, encoding="utf-8", check=False)

    assert tests.returncode == 0, tests.stdout + tests.stderr
    assert old_paths.returncode == 0, old_paths.stderr


def test_every_import_form_in_the_fixture_is_covered() -> None:
    """The fixture holds each form the criterion names, so the byte comparison really checks them."""
    before = {path.relative_to(FIXTURE / "before").as_posix(): path.read_text(encoding="utf-8")
              for path in (FIXTURE / "before").rglob("*.py")}
    joined = "\n".join(before.values())
    assert "from store.catalog import Item as Product, receipt" in joined
    assert "import store.catalog\n" in joined
    assert "from .catalog import Item, find_item" in before["src/store/__init__.py"]
    assert "from . import catalog" in joined and "from .catalog import *" in joined
    assert "__all__ = [" in before["src/store/__init__.py"]
    assert "# Round to cents at the end only." in before["src/store/catalog.py"]


def test_the_package_does_not_import_rope() -> None:
    """No module of Seams imports rope, and running apply's modules leaves rope unloaded."""
    for path in source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(name == "rope" or name.startswith("rope.") for name in names), path
    completed = subprocess.run([sys.executable, "-c", (
        "import sys, codeseams.cli, codeseams.applying.apply, codeseams.moves.move_python\n"
        "assert not any(name == 'rope' or name.startswith('rope.') for name in sys.modules)\n"
    )], env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, encoding="utf-8", check=False)
    assert completed.returncode == 0, completed.stderr


# Criterion 5. A dirty tree or a failing plan check refuses the start and changes nothing.

def test_a_modified_tracked_file_refuses_the_start_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """No branch is made and HEAD, status and files stay the same."""
    root = _fixture_repo(tmp_path)
    with (root / "src" / "store" / "text.py").open("a", encoding="utf-8") as handle:
        handle.write("# edited\n")
    before = _state(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[0].startswith("The working tree has uncommitted changes (src/store/text.py).")
    assert "Nothing was changed." in err[0]
    assert _state(root) == before


def test_an_untracked_file_counts_as_an_uncommitted_change(tmp_path: Path, monkeypatch, capsys) -> None:
    """An untracked file refuses the start too. Only the plan file and the .seams folder are allowed."""
    root = _fixture_repo(tmp_path)
    (root / "notes.txt").write_text("to do\n", encoding="utf-8")
    (root / ".seams").mkdir()
    (root / ".seams" / "questions.json").write_text("[]", encoding="utf-8")
    before = _state(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "(notes.txt)" in err[0]
    assert _state(root) == before


def test_a_failing_plan_check_refuses_the_start_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """A plan that leaves a definition out exits 1 with the check's problems and makes no branch."""
    root = _fixture_repo(tmp_path)
    plan = (FIXTURE / "seams.plan.toml").read_text(encoding="utf-8").replace('"src/store/cli.py::main"', "")
    (root / "seams.plan.toml").write_text(plan, encoding="utf-8")
    before = _state(root)

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "src/store/cli.py::main is missing. It is defined in src/store/cli.py and no module lists it." in out
    assert err[-1] == "seams apply moved nothing."
    assert _state(root) == before


def test_a_missing_plan_refuses_the_start_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no plan file the check cannot run, so apply exits 2 and changes nothing."""
    root = _fixture_repo(tmp_path)
    (root / "seams.plan.toml").unlink()
    before = _state(root)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert err[0].startswith("Plan error. seams.plan.toml was not found.")
    assert _state(root) == before


def test_outside_a_git_repository_apply_refuses_and_changes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """A valid plan in a folder that is not a git repository exits 2 with one sentence."""
    files = {"app.py": "def first():\n    return 1\n",
             "seams.plan.toml": _plan(("steps", "Runs the steps.", ["app.py::first"]))}
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    before = _files(tmp_path)

    code, _, err = _apply(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert err == ["seams apply needs a git repository with at least one commit."]
    assert _files(tmp_path) == before


# Criterion 6. A reference the mover cannot rewrite stops it, and the rollback applies.

FIVE = {f"app/{name}.py": f'"""The {name} file."""\n\n\ndef {name}_job():\n    return "{name}"\n'
        for name in ("one", "two", "three", "four", "five")}
FIVE["app/__init__.py"] = '"""The app."""\n'
FIVE_PLAN = _plan(*[(f"{name}_work", f"Does the {name} job.", [f"app/{name}.py::{name}_job"])
                    for name in ("one", "two", "three", "four", "five")])


def _assert_rolled_back(root: Path, before: tuple, scratch: set[str], err: list[str]) -> str:
    """Check the start branch is back as it was and return the kept failed branch."""
    assert _state(root)[:2] == before[:2]
    assert _state(root)[3:] == before[3:]
    assert _git(root, "worktree", "list").count("\n") == 1
    assert _scratch_folders() == scratch
    failed = [line.strip().lstrip("* ") for line in _git(root, "branch", "--list", "seams/failed-*").splitlines()]
    assert len(failed) == 1 and f"kept on branch {failed[0]} for a look." in err[-1]
    assert not _git(root, "branch", "--list", "seams/apply-*").strip()
    return failed[0]


def _assert_nothing_changed(root: Path, before: tuple, scratch: set[str], err: list[str]) -> None:
    """Check a refusal made no branch, left no scratch copy and changed nothing, and said so."""
    assert _state(root) == before
    assert _scratch_folders() == scratch
    assert err[-1] == "seams apply moved nothing."


def test_a_moved_name_in_a_string_in_module_3_of_5_stops_and_rolls_back(tmp_path: Path, monkeypatch, capsys) -> None:
    """A string naming app.three.three_job blocks the third move. The check lists it and apply changes nothing."""
    files = {**FIVE, "app/runner.py": '"""Runs jobs."""\n\n\ndef run():\n    return "app.three:three_job"\n'}
    plan = FIVE_PLAN.replace('members = ["app/five.py::five_job"]',
                             'members = ["app/five.py::five_job", "app/runner.py::run"]')
    root = _repo(tmp_path / "five", files, plan)
    before, scratch = _state(root), _scratch_folders()

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert ("Module three_work cannot move. app/runner.py line 5 names three_job in the string "
            "'app.three:three_job'.") in out[0]
    _assert_nothing_changed(root, before, scratch, err)
    assert _git(root, "rev-list", "--count", "main").strip() == "1"


def test_a_dynamic_import_stops_the_mover_and_rolls_back(tmp_path: Path, monkeypatch, capsys) -> None:
    """An import by a name known only when the code runs could reach any moved name, so the mover stops."""
    files = {**FIVE, "app/loader.py": ('"""Loads plugins."""\n\nimport importlib\n\n\n'
                                       'def load(name):\n    return importlib.import_module(name)\n')}
    plan = FIVE_PLAN.replace('members = ["app/five.py::five_job"]',
                             'members = ["app/five.py::five_job", "app/loader.py::load"]')
    root = _repo(tmp_path / "five", files, plan)
    before, scratch = _state(root), _scratch_folders()

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "app/loader.py line 7 imports a module by a name known only when it runs." in out[0]
    assert "list the file in runtime_imports_checked in seams.toml." in out[0]
    _assert_nothing_changed(root, before, scratch, err)


def test_a_dynamic_import_in_a_checked_file_does_not_stop_the_mover(tmp_path: Path, monkeypatch, capsys) -> None:
    """The developer read the runtime import and listed its file, so the mover trusts it and goes ahead."""
    files = {**FIVE, "seams.toml": 'runtime_imports_checked = ["app/loader.py"]\n' + PASSING_PROOF,
             "app/loader.py": ('"""Loads plugins."""\n\nimport importlib\n\n\n'
                               'def load(name):\n    return importlib.import_module(name)\n')}
    plan = FIVE_PLAN.replace('members = ["app/five.py::five_job"]',
                             'members = ["app/five.py::five_job", "app/loader.py::load"]')
    root = _repo(tmp_path / "five", files, plan)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err


def test_an_import_looping_over_a_literal_list_of_other_modules_does_not_stop_the_mover(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """for name in ('json', 'csv'): __import__(name) can only import those two, so the move goes ahead."""
    files = {**FIVE, "app/loader.py": ('"""Loads helpers."""\n\n\n'
                                       "for name in ('json', 'csv'):\n    __import__(name)\n")}
    root = _repo(tmp_path / "five", files, FIVE_PLAN)

    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, err


def test_getattr_on_the_old_module_with_a_moved_name_stops_the_mover(tmp_path: Path, monkeypatch, capsys) -> None:
    """getattr(module, "name") and mock.patch.object(module, "name") read a moved name from a string."""
    files = {**FIVE, "app/reader.py": ('"""Reads jobs."""\n\nfrom app import one\n\n\n'
                                       'def read():\n    return getattr(one, "one_job")()\n')}
    plan = FIVE_PLAN.replace('members = ["app/five.py::five_job"]',
                             'members = ["app/five.py::five_job", "app/reader.py::read"]')
    root = _repo(tmp_path / "five", files, plan)
    before, scratch = _state(root), _scratch_folders()

    code, out, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "app/reader.py line 7 names one_job in a string next to its old module." in out[0]
    _assert_nothing_changed(root, before, scratch, err)


def test_an_interrupt_during_apply_rolls_back_the_same_way(tmp_path: Path, monkeypatch, capsys) -> None:
    """Ctrl-C part way through leaves the start branch as it was and keeps the partial branch."""
    root = _repo(tmp_path / "five", FIVE, FIVE_PLAN)
    before, scratch = _state(root), _scratch_folders()
    real_move, calls = codeseams.applying.apply.move, []

    def interrupted(*arguments: object):
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return real_move(*arguments)

    monkeypatch.setattr(codeseams.applying.apply, "move", interrupted)
    code, _, err = _apply(root, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert err[0].startswith("The apply was interrupted while moving code.")
    _assert_rolled_back(root, before, scratch, err)
