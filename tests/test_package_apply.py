"""Test that seams apply --package makes an agreed candidate a uv workspace package and keeps old imports working."""

from __future__ import annotations

import ast
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from own_source import source_file
from uv_cache import BUILD_PACKAGES, seed

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 only
    import tomli as tomllib

IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

ROOT_PYPROJECT = """[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "shop"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = []

[tool.hatch.build.targets.wheel]
packages = ["src/shop"]

[tool.seams.proof]
test_command = "python tests/check.py"
"""

MONEY = "\n".join([
    '"""Format and parse money amounts for display."""', "", "from __future__ import annotations", "",
    "import decimal", "", "CURRENCY = 'EUR'", "", "",
    "def format_price(cents):", '    """Format cents as a price."""', "    return f'{_whole(cents)} {CURRENCY}'", "", "",
    "def parse_price(text):", '    """Parse a price into cents."""', "    return int(decimal.Decimal(text.split()[0]) * 100)",
    "", "", "def _whole(cents):", "    return decimal.Decimal(cents) / 100", "", "",
    "_TABLE = [", *(f"    {number}," for number in range(60)), "]", ""])

SHOP = {
    "pyproject.toml": ROOT_PYPROJECT,
    # The proof's test command. It puts the source folders on the path, as an installed environment would.
    "tests/check.py": ('"""Check the shop through its old import paths."""\nimport glob\nimport sys\n\n'
                 'sys.path[:0] = ["src", *sorted(glob.glob("packages/*/src"))]\n\n'
                 "from shop.cart import label  # noqa: E402\nfrom shop.orders import slug_line  # noqa: E402\n\n"
                 'assert label(150) == "1.5 EUR!100", label(150)\nassert slug_line("A b") == "a-b|A B!", slug_line("A b")\n'),
    "src/shop/__init__.py": '"""A small shop."""\n',
    "src/shop/money.py": MONEY,
    "src/shop/textkit/__init__.py": '"""Clean up text for slugs and headings."""\n\nfrom .clean import shout\n',
    "src/shop/textkit/clean.py": ("import unicodedata\n\nfrom shop.textkit.table import WORDS\n\n\n"
                                  "def slugify(text):\n    text = unicodedata.normalize('NFKD', text)\n"
                                  "    return '-'.join(text.lower().split())\n\n\n"
                                  "def shout(text):\n    return text.upper() + '!' * len(WORDS[:1])\n"),
    "src/shop/textkit/table.py": "WORDS = [\n" + "".join(f"    'w{number}',\n" for number in range(60)) + "]\n",
    "src/shop/textkit/test_clean.py": ("from shop.textkit.clean import slugify\n\n\ndef test_slug():\n"
                                       "    assert slugify('A b') == 'a-b'\n"),
    "src/shop/cart.py": ('"""Cart."""\nimport shop.money as m\nfrom shop.money import format_price\n\n\n'
                         'def label(cents):\n    return format_price(cents) + "!" + str(m.parse_price("1.00"))\n'),
    "src/shop/orders.py": ('"""Orders."""\nimport shop.textkit as tk\nfrom shop.textkit.clean import slugify\n\n\n'
                           'def slug_line(text):\n    return slugify(text) + "|" + tk.shout(text)\n'),
}


@pytest.fixture(autouse=True)
def clean_git(monkeypatch):
    """Give git an identity, keep the user's git config out and put this Python first on the path."""
    for name, value in IDENTITY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if apply loads a model or opens a socket in this process."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("seams apply must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _git(root: Path, *arguments: str) -> str:
    """Run git in *root* and return its output."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True).stdout


def _repo(root: Path, files: dict[str, str] | None = None, drop: tuple[str, ...] = ()) -> Path:
    """Make a git repository with one commit holding the shop, changed by *files* and without *drop*."""
    merged = {**SHOP, **(files or {})}
    for name, text in merged.items():
        if name in drop:
            continue
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    return root


def _seams(root: Path, monkeypatch, capsys, *arguments: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _files(root: Path) -> dict[str, bytes]:
    """Return every file in the working tree outside .git and .seams, with its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and not {".git", ".seams", ".venv", "__pycache__"} & set(path.relative_to(root).parts)}


def _toml(path: Path) -> dict:
    """Parse a TOML file."""
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _python(root: Path, code: str, *options: str, executable: str = sys.executable) -> subprocess.CompletedProcess:
    """Run Python in a fresh interpreter in *root*, with the source folders on the path unless it is a venv."""
    paths = "" if executable != sys.executable else (
        "import glob, sys; sys.path[:0] = ['src', *sorted(glob.glob('packages/*/src'))]\n")
    return subprocess.run([executable, *options, "-c", paths + code], cwd=root, capture_output=True,
                          encoding="utf-8", check=False)


def test_apply_makes_a_uv_workspace_member_and_creates_the_missing_config(
        tmp_path: Path, monkeypatch, capsys, no_model_or_network, standalone) -> None:
    root = _repo(tmp_path / "shop")
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert "Made the package shop-money in packages/shop-money from src/shop/money.py, with 2 public names. " \
           "Import it as shop_money." in out
    assert "Model calls: 0. Tokens: 0. Cost: 0." in out
    data = _toml(root / "pyproject.toml")
    assert data["tool"]["uv"]["workspace"]["members"] == ["packages/shop-money"]
    assert "shop-money" in data["project"]["dependencies"]
    assert data["tool"]["uv"]["sources"]["shop-money"] == {"workspace": True}
    assert _git(root, "status", "--porcelain") == ""
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").startswith("seams/apply-")


def test_the_package_has_its_own_pyproject_with_name_version_and_dependencies(
        tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    # The standalone-install step installs the declared dependency, so it must be in the seeded cache.
    seed(standalone, ("libcst", "pyyaml", "typing-extensions"))
    if not (standalone / "wheels-v7" / "pypi" / "libcst").is_dir():
        pytest.skip("the local uv cache has no libcst, which this package declares")
    files = {"src/shop/money.py": MONEY.replace("import decimal\n", "import decimal\n\nimport libcst\n"),
             "pyproject.toml": ROOT_PYPROJECT.replace("dependencies = []", 'dependencies = ["LibCST>=1.1", "rich"]')}
    root = _repo(tmp_path / "shop", files)
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/money.py", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    project = _toml(root / "packages/shop-money/pyproject.toml")["project"]
    assert (project["name"], project["version"]) == ("shop-money", "0.1.0")
    assert project["dependencies"] == ["LibCST>=1.1"]
    assert project["requires-python"] == ">=3.10"
    assert project["description"] == "Format and parse money amounts for display."


def test_the_public_interface_is_exactly_the_names_other_code_imports(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    # format_price comes from `from shop.money import format_price`, parse_price from `import shop.money as m; m.x`.
    probe = ("import shop_money\nprint(sorted(shop_money.__all__))\nspace = {}\n"
             "exec('from shop_money import *', space)\nprint(sorted(k for k in space if k != '__builtins__'))")
    done = _python(root, probe)
    assert done.stdout.splitlines() == ["['format_price', 'parse_price']"] * 2, done.stderr


def test_old_paths_give_the_same_objects_and_warn_with_the_new_path(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    strict = _python(root, "import shop.money", "-W", "error::DeprecationWarning")
    assert strict.returncode != 0
    assert "DeprecationWarning: shop.money moved to shop_money. Import from shop_money instead." in strict.stderr
    same = ("import shop.money as old, shop_money as new\n"
            "print(all(getattr(old, n) is getattr(new, n) for n in ['format_price', 'parse_price', 'CURRENCY', "
            "'_whole', '_TABLE']))\nprint(old.__all__ == new.__all__)\n"
            "from shop.money import _whole\nprint(_whole is new._whole)")
    assert _python(root, same).stdout.split() == ["True", "True", "True"]


def test_a_directory_module_keeps_every_submodule_path_and_binds_names_from_its_files(
        tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    code, _out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")
    assert code is ExitCode.CLEAN, err
    init = (root / "packages/shop-textkit/src/shop_textkit/__init__.py").read_text(encoding="utf-8")
    assert "from .clean import slugify" in init and '__all__ = ["shout", "slugify"]' in init
    clean = (root / "packages/shop-textkit/src/shop_textkit/clean.py").read_text(encoding="utf-8")
    assert "from shop_textkit.table import WORDS" in clean
    assert (root / "packages/shop-textkit/src/shop_textkit/test_clean.py").is_file()
    assert not (root / "src/shop/textkit/test_clean.py").exists()
    probe = ("import shop.textkit.clean as old, shop_textkit.clean as new, shop.textkit.table as table\n"
             "import shop_textkit\nprint(old.slugify is new.slugify, table.WORDS is shop_textkit.table.WORDS)")
    assert _python(root, probe).stdout.split() == ["True", "True"]
    strict = _python(root, "import shop.textkit.clean", "-W", "error::DeprecationWarning")
    assert "moved to shop_textkit" in strict.stderr


def test_the_readme_says_what_it_is_for_when_to_use_it_and_every_public_name(
        tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    readme = (root / "packages/shop-money/README.md").read_text(encoding="utf-8")
    sections = readme.split("\n## ")
    assert [section.splitlines()[0] for section in sections[1:]] == [
        "Purpose", "When to use", "Public names", "Old import path"]
    assert "Format and parse money amounts for display." in sections[1]
    assert "Use it when your code needs `format_price` and `parse_price`." in sections[2]
    assert "- `format_price`" in sections[3] and "- `parse_price`" in sections[3]


def test_a_member_glob_that_already_matches_is_not_added_again(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    pyproject = ROOT_PYPROJECT + '\n[tool.uv.workspace]\nmembers = ["packages/*"]\n'
    root = _repo(tmp_path / "shop", {"pyproject.toml": pyproject})
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    assert _toml(root / "pyproject.toml")["tool"]["uv"]["workspace"]["members"] == ["packages/*"]


def test_a_repository_with_no_pyproject_gets_a_virtual_workspace(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop", {"seams.toml": '[proof]\ntest_command = "python tests/check.py"\n'},
                 drop=("pyproject.toml",))
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert (root / "pyproject.toml").read_text(encoding="utf-8") == (
        '[tool.uv.workspace]\nmembers = ["packages/shop-money"]\n')
    assert "requires-python" not in _toml(root / "packages/shop-money/pyproject.toml")["project"]


# Refusals change nothing.

@pytest.mark.parametrize(("files", "wanted", "said"), [
    ({}, "cart", "cart is not a package candidate, so there is nothing agreed to make."),
    ({"src/shop/money.py": MONEY.replace("import decimal\n", "import decimal\n\nimport libcst\n")}, "money",
     "src/shop/money.py imports libcst, which the root pyproject.toml does not list"),
    ({"pyproject.toml": ROOT_PYPROJECT + '\n[tool.pytest.ini_options]\nfilterwarnings = ["error"]\n'}, "money",
     "The pytest settings in pyproject.toml turn warnings into errors."),
    ({"pytest.ini": "[pytest]\naddopts = -W error::DeprecationWarning\n"}, "money",
     "The pytest settings in pytest.ini turn warnings into errors."),
    ({"packages/shop-money/notes.txt": "taken\n"}, "money",
     "The new package would be called shop-money, but packages/shop-money already exists."),
    ({"pyproject.toml": ROOT_PYPROJECT.replace("dependencies = []", 'dynamic = ["dependencies"]')}, "money",
     "The root project declares its dependencies as dynamic"),
    ({"src/shop/textkit/clean.py": SHOP["src/shop/textkit/clean.py"] + "\nimport shop.textkit.table\n"},
     "src/shop/textkit", "imports its own module as `import shop.textkit.table`"),
])
def test_a_refusal_exits_1_and_changes_nothing(tmp_path: Path, monkeypatch, capsys, files, wanted, said) -> None:
    root = _repo(tmp_path / "shop", files)
    before = (_git(root, "rev-parse", "HEAD"), _git(root, "branch", "--list"), _files(root))
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", wanted)
    assert code is ExitCode.PROBLEMS_FOUND
    assert said in " ".join(err) and err[-1].endswith("Nothing was changed.")
    assert (_git(root, "rev-parse", "HEAD"), _git(root, "branch", "--list"), _files(root)) == before


def test_plan_and_package_together_is_a_usage_error(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--plan", "x.toml", "--package", "money")[0] is ExitCode.TOOL_ERROR


# Proof, rollback and undo cover the new package.

def test_the_proof_checks_moved_definitions_and_old_imports(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN
    report = json.loads("\n".join(out))
    checks = {check["check"]: check for check in report["proof"]["checks"]}
    assert checks["tests"]["status"] == "pass"
    assert checks["syntax trees"]["status"] == "pass"
    assert checks["old imports"]["status"] == "pass"
    assert report["package"]["public_names"] == ["format_price", "parse_price"]
    assert report["usage"]["calls"] == 0


def test_a_failed_proof_restores_the_whole_tree(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    pyproject = ROOT_PYPROJECT + 'output_commands = ["python -c \\"import os; print(os.path.isdir(\'packages\'))\\""]\n'
    root = _repo(tmp_path / "shop", {"pyproject.toml": pyproject})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, _out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.PROBLEMS_FOUND
    assert "The proof failed at output commands." in " ".join(err)
    assert (_git(root, "rev-parse", "HEAD"), _files(root)) == before
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    kept = [line.strip() for line in _git(root, "branch", "--list", "seams/failed-*").splitlines()]
    assert len(kept) == 1 and "packages/shop-money/pyproject.toml" in _git(root, "show", "--name-only", kept[0])


def test_undo_after_the_package_restores_the_starting_tree(tmp_path: Path, monkeypatch, capsys, standalone) -> None:
    root = _repo(tmp_path / "shop")
    start_tree = _git(root, "rev-parse", "HEAD^{tree}")
    before = _files(root)
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "src/shop/textkit")[0] is ExitCode.CLEAN
    assert (root / "packages/shop-textkit").is_dir()
    code, _out, err = _seams(root, monkeypatch, capsys, "undo")
    assert code is ExitCode.CLEAN, err
    assert _git(root, "rev-parse", "HEAD^{tree}") == start_tree
    assert _files(root) == before
    assert not (root / "packages").exists()


# uv itself, offline.

def _seed_uv_cache(target: Path) -> Path:
    """Copy the build backend's wheels from the user's uv cache into a fresh writable cache, or skip the test.

    Tests never use the network, so uv runs with --offline against this cache.
    """
    problem = seed(target, BUILD_PACKAGES)
    if problem:
        pytest.skip(problem)
    return target


def _uv_environment(cache: Path, log: Path, proxy: int) -> dict[str, str]:
    """Point uv at the seeded cache, every HTTP client at a recording proxy and twine, npm and pip at stubs."""
    stubs = log.parent / "stubs"
    stubs.mkdir()
    real = shutil.which("uv")
    for name in ("twine", "npm", "pip", "uv"):
        tail = f'exec "{real}" "$@"\n' if name == "uv" else "exit 1\n"
        (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{tail}', encoding="utf-8")
        (stubs / name).chmod(0o755)
    address = f"http://127.0.0.1:{proxy}"
    return {"UV_CACHE_DIR": str(cache), "UV_PYTHON_DOWNLOADS": "never", "UV_PYTHON": sys.executable,
            "HTTP_PROXY": address, "HTTPS_PROXY": address, "ALL_PROXY": address, "NO_PROXY": "",
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}


def _recording_proxy() -> tuple[socket.socket, list[bytes]]:
    """Start a proxy on a free port that records every connection and answers none."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    seen: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            seen.append(connection.recv(200))
            connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return server, seen


def test_uv_sync_offline_succeeds_and_no_registry_or_publish_step_runs(tmp_path: Path, monkeypatch, capsys) -> None:
    cache = _seed_uv_cache(tmp_path / "uv-cache")
    server, seen = _recording_proxy()
    log = tmp_path / "tools" / "calls.log"
    log.parent.mkdir()
    for key, value in _uv_environment(cache, log, server.getsockname()[1]).items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "shop"
    root.mkdir()
    (root / "pyproject.toml").write_text(ROOT_PYPROJECT, encoding="utf-8")
    subprocess.run(["uv", "lock", "--offline"], cwd=root, check=True, capture_output=True)
    log.write_text("", encoding="utf-8")
    _repo(root, {"uv.lock": (root / "uv.lock").read_text(encoding="utf-8")})
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    calls = log.read_text(encoding="utf-8").splitlines()
    # Apply locks offline, then the standalone-install step makes a venv and installs into it, offline too.
    assert calls[0] == "uv lock --offline --no-progress"
    assert [call.split()[:2] for call in calls[1:]] == [["uv", "venv"], ["uv", "pip"]]
    assert all("--offline" in call.split() for call in calls)
    assert "shop-money" in (root / "uv.lock").read_text(encoding="utf-8")
    synced = subprocess.run(["uv", "sync", "--offline", "--locked"], cwd=root, capture_output=True, encoding="utf-8",
                            check=False)
    assert synced.returncode == 0, synced.stderr
    venv_python = str(root / ".venv" / "bin" / "python")
    same = "import shop.money as old, shop_money as new\nprint(old.format_price is new.format_price)"
    assert _python(root, same, executable=venv_python).stdout.split() == ["True"]
    strict = _python(root, "import shop.money", "-W", "error::DeprecationWarning", executable=venv_python)
    assert "shop.money moved to shop_money" in strict.stderr
    server.close()
    assert seen == []
    assert all(call.split()[0] == "uv" for call in calls)
    assert not any(word in line for line in calls for word in ("publish", "upload", "twine", "npm"))


def test_the_new_modules_have_docstrings_and_short_functions() -> None:
    for name in ("package_spec", "package_checks", "package_files", "package_make", "package_apply",
                 "workspace_toml"):
        tree = ast.parse(source_file(name).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), name
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno - node.lineno + 1 <= 40, f"{name}.{node.name}"


# The root pyproject.toml is edited as text, keeping comments and layout.

def test_a_multiline_dependency_list_with_comments_gets_the_package_as_its_first_item() -> None:
    from codeseams.package_map.workspace_toml import add_member

    text = ('[project]\nname = "shop"\ndependencies = [\n    "rich>=13",  # pretty ] output\n    "x[y]",\n]\n\n'
            '[tool.uv.sources]\nother = { path = "../other" }\n')
    edited = add_member(text, "packages/shop-money", "shop-money")
    assert '    "shop-money",\n    "rich>=13",  # pretty ] output\n' in edited
    data = tomllib.loads(edited)
    assert data["project"]["dependencies"] == ["shop-money", "rich>=13", "x[y]"]
    assert data["tool"]["uv"]["sources"] == {"shop-money": {"workspace": True}, "other": {"path": "../other"}}
    assert data["tool"]["uv"]["workspace"]["members"] == ["packages/shop-money"]


@pytest.mark.parametrize(("text", "said"), [
    ('[project]\nname = "shop"\ndynamic = ["dependencies"]\n', "dynamic"),
    ('[project]\nname = "shop"\n\n[tool.uv]\nsources = { a = { path = "a" } }\n', "inline"),
    ('[project]\nname = "shop"\n\n[tool.uv.workspace]\nmembers = ["libs/*"]\nexclude = ["packages/*"]\n', "excludes"),
])
def test_a_root_pyproject_that_cannot_be_edited_safely_is_refused(text: str, said: str) -> None:
    from codeseams.package_map.workspace_toml import WorkspaceError, add_member

    with pytest.raises(WorkspaceError, match=said):
        add_member(text, "packages/shop-money", "shop-money")
