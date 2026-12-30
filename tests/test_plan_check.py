"""Test that seams plan --check checks a hand-edited plan quickly, with no model."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from codeseams.cli import run
from codeseams.exits import ExitCode

ROOT = Path(__file__).parents[1]


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small repository."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _plan(*modules: tuple[str, str, list[str]]) -> str:
    """Return plan TOML for (name, purpose, members) triples."""
    parts = ["version = 1", "seed = 0"]
    for name, purpose, members in modules:
        listed = ", ".join(f'"{member}"' for member in members)
        parts.append(f'\n[[module]]\nname = "{name}"\npurpose = "{purpose}"\nmembers = [{listed}]')
    return "\n".join(parts) + "\n"


def _check(root: Path, monkeypatch, capsys, *extra: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run the check in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(["plan", "--check", *extra])
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


APP = {"app.py": "def first():\n    return second()\n\ndef second():\n    return 1\n\nclass Third:\n    pass\n"}


def test_valid_plan_prints_one_success_line_and_exits_0(tmp_path: Path, monkeypatch, capsys) -> None:
    """A plan that places every definition once passes with one line on stdout and nothing on stderr."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("steps", "Runs the steps.", ["app.py::first", "app.py::second"]),
        ("shapes", "Holds the shapes.", ["app.py::Third"]),
    )})

    code, out, err = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out == ["The plan is valid. It places all 3 definitions once in 2 modules and adds no import cycle."]
    assert err == []


def test_missing_duplicated_and_unknown_are_listed_with_file_and_modules(tmp_path: Path, monkeypatch, capsys) -> None:
    """Each placement problem names the definition, its source file and the modules involved."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("steps", "Runs the steps.", ["app.py::first", "app.py::gone"]),
        ("second_step", "Holds the second step.", ["app.py::first"]),
    )})

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "app.py::second is missing. It is defined in app.py and no module lists it." in out
    assert "app.py::Third is missing. It is defined in app.py and no module lists it." in out
    assert ("app.py::first is duplicated. It is defined in app.py and listed in modules second_step and steps."
            in out)
    assert "app.py::gone is unknown. Module steps lists it, but app.py has no such definition." in out
    assert out[-1] == "The plan is not valid. It has 4 problems."


def test_listing_a_member_twice_in_one_module_is_a_duplicate(tmp_path: Path, monkeypatch, capsys) -> None:
    """A copy inside the same module is caught too."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("steps", "Runs the steps.", ["app.py::first", "app.py::second", "app.py::Third", "app.py::first"]),
    )})

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert "app.py::first is duplicated. It is defined in app.py and listed twice in module steps." in out


def test_unnamed_modules_and_empty_purposes_make_the_plan_invalid(tmp_path: Path, monkeypatch, capsys) -> None:
    """Any name starting with unnamed_ and any blank purpose is listed, and the check fails."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("unnamed_7", "Runs the steps.", ["app.py::first", "app.py::second"]),
        ("shapes", "   ", ["app.py::Third"]),
    )})

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == [
        "Module unnamed_7 still has a placeholder name. Give it a real one.",
        "Module shapes has an empty purpose. Say in one sentence what it is for.",
        "The plan is not valid. It has 2 problems.",
    ]


def test_a_name_with_two_leading_underscores_makes_the_plan_invalid(tmp_path: Path, monkeypatch, capsys) -> None:
    """Python mangles such a name inside a class body, so an import of it there would break."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("__main___steps", "Runs the steps.", ["app.py::first", "app.py::second", "app.py::Third"]),
    )})

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("Module __main___steps starts with two underscores.")


def test_fresh_no_model_plan_fails_until_named(tmp_path: Path, monkeypatch, capsys) -> None:
    """A plan written with no model fails the check because its modules are unnamed."""
    _write(tmp_path, APP)
    monkeypatch.chdir(tmp_path)
    assert run(["plan"]) is ExitCode.CLEAN
    capsys.readouterr()

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert any("placeholder name" in line for line in out)
    assert not any("missing" in line or "duplicated" in line or "unknown" in line for line in out)


def test_splitting_one_file_into_two_modules_that_use_each_other_is_a_new_cycle(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """One file is never a cycle, so two modules cut from it that import each other add one."""
    _write(tmp_path, {
        "app.py": "def ping(n):\n    return pong(n - 1)\n\ndef pong(n):\n    return ping(n) if n else 0\n",
        "seams.plan.toml": _plan(("pinger", "Sends pings.", ["app.py::ping"]),
                                 ("ponger", "Sends pongs.", ["app.py::pong"])),
    })

    code, out, err = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == ["New import cycle pinger -> ponger -> pinger.", "The plan is not valid. It has 1 problem."]
    assert err == []


def test_three_module_cycle_starts_at_the_first_name_and_follows_the_imports(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """The cycle is the ordered list of modules, each importing the next."""
    _write(tmp_path, {
        "app.py": "def one():\n    return two()\n\ndef two():\n    return three()\n\n"
                  "def three():\n    return one()\n",
        "seams.plan.toml": _plan(("zeta", "Holds one.", ["app.py::one"]),
                                 ("alpha", "Holds two.", ["app.py::two"]),
                                 ("mid", "Holds three.", ["app.py::three"])),
    })

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0] == "New import cycle alpha -> mid -> zeta -> alpha."


def test_cycle_already_in_the_code_is_a_warning_only(tmp_path: Path, monkeypatch, capsys) -> None:
    """Files that already import each other give a warning on stderr and the check still passes."""
    _write(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from pkg import b\n\ndef a_fn():\n    return b.b_fn()\n",
        "pkg/b.py": "from pkg import a\n\ndef b_fn():\n    return a.a_fn()\n",
        "seams.plan.toml": _plan(("starter", "Starts work.", ["pkg/a.py::a_fn"]),
                                 ("finisher", "Finishes work.", ["pkg/b.py::b_fn"])),
    })

    code, out, err = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert len(out) == 1 and out[0].startswith("The plan is valid.")
    assert err == [("Warning. The import cycle finisher -> starter -> finisher is already in the code, "
                    "so it does not fail the check.")]


def test_mixing_an_old_cycle_with_a_new_import_is_still_new(tmp_path: Path, monkeypatch, capsys) -> None:
    """An old cycle does not excuse a module cycle that also needs an import the code never had in a cycle."""
    _write(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from pkg import b\n\ndef a_fn():\n    return b.b_fn()\n",
        "pkg/b.py": "from pkg import a\n\ndef b_fn():\n    return a.a_fn()\n",
        "pkg/c.py": "from pkg.a import a_fn\n\ndef c_one():\n    return c_two()\n\ndef c_two():\n    return a_fn()\n",
        "seams.plan.toml": _plan(("left", "Left side.", ["pkg/a.py::a_fn"]),
                                 ("right", "Right side.", ["pkg/b.py::b_fn", "pkg/c.py::c_one"]),
                                 ("third", "Third side.", ["pkg/c.py::c_two"])),
    })

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.PROBLEMS_FOUND
    assert out == ["New import cycle left -> right -> third -> left.", "The plan is not valid. It has 1 problem."]


def test_file_that_is_not_toml_exits_2_and_names_the_line(tmp_path: Path, monkeypatch, capsys) -> None:
    """A broken plan file is a tool error with the line of the mistake."""
    _write(tmp_path, {**APP, "seams.plan.toml": 'version = 1\n\n[[module]]\nname = "x"\npurpose = \n'})

    code, out, err = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.TOOL_ERROR
    assert out == []
    assert err[0].startswith("Plan error. seams.plan.toml is not valid TOML at line 5.")


def test_missing_plan_and_wrong_shape_exit_2(tmp_path: Path, monkeypatch, capsys) -> None:
    """A missing file or a module without its required fields cannot be checked."""
    _write(tmp_path, APP)
    code, _, err = _check(tmp_path, monkeypatch, capsys)
    assert code is ExitCode.TOOL_ERROR
    assert "seams.plan.toml was not found" in err[0]

    _write(tmp_path, {"other.toml": '[[module]]\nname = "x"\npurpose = "Does x."\nmembers = "app.py::first"\n'})
    code, _, err = _check(tmp_path, monkeypatch, capsys, "--plan", "other.toml")
    assert code is ExitCode.TOOL_ERROR
    assert err == ["Plan error. Module x in other.toml needs members as a list of strings."]


def test_unparseable_source_is_a_warning_not_an_unknown(tmp_path: Path, monkeypatch, capsys) -> None:
    """Members from a file that does not parse are skipped with a warning naming the file and line."""
    _write(tmp_path, {**APP, "broken.py": "def ok():\n    pass\n\ndef bad(:\n", "seams.plan.toml": _plan(
        ("steps", "Runs the steps.", ["app.py::first", "app.py::second", "app.py::Third", "broken.py::ok"]),
    )})

    code, out, err = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN, out
    assert err == ["Warning. broken.py cannot be parsed (line 4), so its definitions are not checked."]


def test_check_makes_no_model_call_and_no_network_request(tmp_path: Path, monkeypatch, capsys) -> None:
    """With a model configured, the check never loads it and never opens a socket."""
    _write(tmp_path, {
        **APP,
        "pyproject.toml": '[tool.seams.model]\nprovider = "ollama"\nmodel = "gemma3:4b"\n',
        "seams.plan.toml": _plan(("steps", "Runs the steps.", ["app.py::first", "app.py::second"]),
                                 ("shapes", "Holds the shapes.", ["app.py::Third"])),
    })

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("plan --check must not reach a model or the network")

    monkeypatch.setattr("codeseams.cli.load_model", refuse)
    monkeypatch.setattr("codeseams.models.load", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)

    code, out, _ = _check(tmp_path, monkeypatch, capsys)

    assert code is ExitCode.CLEAN
    assert out[0].startswith("The plan is valid.")


def _large_repo(root: Path, files: int = 250) -> None:
    """Write a Python package of about 50,000 lines with imports between files."""
    package = root / "pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('"""Package."""\n')
    for index in range(files):
        lines = [f'"""Module {index}."""']
        lines += [f"from pkg.m{other} import f{other}_0" for other in (index - 1, index - 7) if other >= 0]
        lines.append(f"VALUE_{index} = {index}")
        for number in range(10):
            body = [f"    x = x + {step} + VALUE_{index}" for step in range(16)]
            back = f"f{index - 1}_0(x)" if index else "x"
            lines += ["", f"def f{index}_{number}(x):", f'    """Do step {number}."""', *body, f"    return {back}"]
        lines += ["", f"class C{index}:", '    """A class."""', *["    size = 1"] * 4]
        (package / f"m{index}.py").write_text("\n".join(lines) + "\n")


@pytest.mark.skipif(os.environ.get("SEAMS_SKIP_SLOW") == "1", reason="slow tests turned off")
def test_check_on_a_50000_line_repo_finishes_each_of_3_cold_runs_in_under_10_seconds(tmp_path: Path) -> None:
    """Each run is a fresh process with no cache, timed from start to exit."""
    _large_repo(tmp_path)
    total = sum(len(path.read_text().splitlines()) for path in tmp_path.rglob("*.py"))
    assert 45_000 <= total <= 55_000
    modules = []
    for index in range(250):
        members = [f"pkg/m{index}.py::{name}" for name in (f"VALUE_{index}", f"C{index}")]
        members += [f"pkg/m{index}.py::f{index}_{number}" for number in range(10)]
        modules.append((f"part_{index}", f"Holds step {index}.", members))
    (tmp_path / "seams.plan.toml").write_text(_plan(*modules))
    for _ in range(3):
        started = time.perf_counter()
        completed = subprocess.run([sys.executable, "-m", "codeseams", "plan", "--check"], cwd=tmp_path,
                                   capture_output=True, check=False, encoding="utf-8",
                                   env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        elapsed = time.perf_counter() - started
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert completed.stdout.startswith("The plan is valid. It places all 3000 definitions once in 250 modules")
        assert elapsed < 10, f"took {elapsed:.1f} seconds"
