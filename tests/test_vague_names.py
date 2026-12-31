"""Test that plans refuse vague module names unless the developer allows them."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

import codeseams.cli
from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.planning.plan_check import Module
from codeseams.planning.vague_names import DEFAULT_VAGUE_NAMES, is_vague, name_parts, refusals, suggest_name

APP = {"app.py": "def first():\n    return second()\n\ndef second():\n    return 1\n\nclass Third:\n    pass\n"}
ALL = ["app.py::first", "app.py::second", "app.py::Third"]


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a small repository."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _plan(*modules: tuple) -> str:
    """Return plan TOML for (name, purpose, members) or (name, purpose, members, allow_vague) tuples."""
    parts = ["version = 1", "seed = 0"]
    for name, purpose, members, *allow in modules:
        listed = ", ".join(f'"{member}"' for member in members)
        parts.append(f'\n[[module]]\nname = "{name}"\npurpose = "{purpose}"\nmembers = [{listed}]')
        if allow:
            parts.append(f"allow_vague = {str(allow[0]).lower()}")
    return "\n".join(parts) + "\n"


def _run(root: Path, monkeypatch, capsys, *arguments: str) -> tuple[ExitCode, list[str], list[str]]:
    """Run seams in *root* and return the exit code, stdout lines and stderr lines."""
    monkeypatch.chdir(root)
    code = run(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err.splitlines()


def _snapshot(root: Path) -> dict[str, bytes]:
    """Return every file under *root* with its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.fixture
def no_model_or_network(monkeypatch):
    """Fail the test if the check loads a model or opens a socket."""
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the vague-name rule must not call a model or the network")

    monkeypatch.setattr(codeseams.cli, "load_model", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


# Criterion 1. plan --check and apply exit 1 and apply moves nothing. plan marks a model's vague name.

def test_check_exits_1_on_a_vague_name(tmp_path: Path, monkeypatch, capsys, no_model_or_network) -> None:
    """A plan that is valid apart from one vague name fails the check."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(("utils", "Runs the steps.", ALL))})

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("Module utils is refused because its name is vague.")
    assert out[-1] == "The plan is not valid. It has 1 problem."


def test_apply_exits_1_on_a_vague_name_and_moves_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """apply refuses before moving anything, so every file stays byte for byte the same."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(("string_utils", "Formats text.", ALL))})
    before = _snapshot(tmp_path)

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "apply")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("Module string_utils is refused because its name is vague.")
    assert _snapshot(tmp_path) == before


def test_apply_reads_the_plan_named_by_the_plan_option(tmp_path: Path, monkeypatch, capsys) -> None:
    """apply checks the plan given with --plan, the same way as plan --check."""
    _write(tmp_path, {**APP, "edited.toml": _plan(("misc", "Holds odd jobs.", ALL))})

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "apply", "--plan", "edited.toml")

    assert code is ExitCode.PROBLEMS_FOUND
    assert out[0].startswith("Module misc is refused")


def test_plan_writes_the_file_and_marks_a_vague_model_name_as_refused(tmp_path: Path, monkeypatch, capsys) -> None:
    """seams plan still writes the plan and exits 0, and its output marks the vague name as refused."""
    _write(tmp_path, {"app.py": "def only():\n    return 1\n"})

    class Model:
        """Propose a vague name with a clear purpose."""

        name = "stub"

        def complete(self, messages: list, **__: object) -> str:
            prompt = messages[0]["content"]
            if not prompt.startswith(("Name and describe", "These module names are vague")):
                return _prediction_answer(prompt)
            return '{"modules": [{"name": "helpers", "purpose": "Parses config files and validates keys."}]}'

    monkeypatch.setattr(codeseams.cli, "load_model", lambda _: Model())
    (tmp_path / "pyproject.toml").write_text('[tool.seams.model]\nprovider = "command"\nargv = ["stub"]\n')

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "plan")

    assert code is ExitCode.CLEAN
    assert (tmp_path / "seams.plan.toml").is_file()
    assert ('Module helpers is refused because its name is vague. Its purpose line is "Parses config files and '
            'validates keys." Try the name config_files, or set allow_vague = true on this module to keep it.'
            in out)
    assert "1 module name is refused. Rename it in seams.plan.toml before seams apply." in out


def test_plan_with_clear_model_names_refuses_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """No refusal lines appear when every proposed name is clear."""
    _write(tmp_path, {"app.py": "def only():\n    return 1\n"})
    monkeypatch.chdir(tmp_path)

    assert run(["plan"]) is ExitCode.CLEAN
    assert "refused" not in capsys.readouterr().out


# Criterion 2. The default list and the matching rule.

@pytest.mark.parametrize("name", [
    "utils", "Utils", "UTILS", "string_utils", "string-helpers", "utils.py", "UserManager", "common/io", "app/misc",
    "HTTPUtils", "miscStuff", "io.common.text",
])
def test_names_refused_by_the_default_list(name: str) -> None:
    """The name or any part of it equals a listed word, with case ignored."""
    assert is_vague(name, DEFAULT_VAGUE_NAMES)


@pytest.mark.parametrize("name", ["utilities", "helper", "commons", "manager2", "Managers", "parses_config"])
def test_names_accepted_by_the_default_list(name: str) -> None:
    """A part must equal a word exactly. There is no plural, prefix or digit matching."""
    assert not is_vague(name, DEFAULT_VAGUE_NAMES)


def test_default_list_is_the_five_words() -> None:
    """The default list is utils, helpers, misc, common and manager."""
    assert set(DEFAULT_VAGUE_NAMES) == {"utils", "helpers", "misc", "common", "manager"}


def test_capital_letters_split_names_and_digits_do_not() -> None:
    """A capital after a lower-case letter splits, and an all-capital run ends before a capitalised word."""
    assert name_parts("HTTPUtils") == ["HTTP", "Utils"]
    assert name_parts("UserManager") == ["User", "Manager"]
    assert name_parts("manager2") == ["manager2"]
    assert name_parts("app/misc.py") == ["app", "misc", "py"]


# Criterion 3. vague_names in [tool.seams.plan] replaces the default list.

def test_configured_list_adds_core_and_drops_misc(tmp_path: Path, monkeypatch, capsys) -> None:
    """Adding core makes core refused, and leaving out misc makes misc accepted."""
    _write(tmp_path, {
        **APP,
        "pyproject.toml": '[tool.seams.plan]\nvague_names = ["utils", "helpers", "common", "manager", "Core"]\n',
        "seams.plan.toml": _plan(
            ("core", "Runs the first step.", ["app.py::first"]),
            ("misc", "Runs the second step.", ["app.py::second"]),
            ("CORE_shapes", "Holds the shapes.", ["app.py::Third"]),
        ),
    })

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert [line.split(" is refused")[0] for line in out if "is refused" in line] == [
        "Module core", "Module CORE_shapes",
    ]
    assert out[-1] == "The plan is not valid. It has 2 problems."


def test_empty_configured_list_refuses_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """vague_names = [] turns the rule off."""
    _write(tmp_path, {
        **APP,
        "pyproject.toml": "[tool.seams.plan]\nvague_names = []\n",
        "seams.plan.toml": _plan(("utils", "Runs the steps.", ALL)),
    })

    code, _, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.CLEAN


def test_standalone_settings_file_holds_the_list_for_a_repo_without_pyproject(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    """A JavaScript repo puts the same key in [plan] of seams.toml."""
    _write(tmp_path, {
        **APP,
        "seams.toml": '[plan]\nvague_names = ["steps"]\n',
        "seams.plan.toml": _plan(("utils", "Runs the steps.", ["app.py::first", "app.py::second"]),
                                 ("steps", "Holds the shapes.", ["app.py::Third"])),
    })

    code, out, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert [line.split(" is refused")[0] for line in out if "is refused" in line] == ["Module steps"]
    assert not any(line.startswith("Module utils") for line in out)


def test_a_list_that_is_not_strings_is_a_settings_error(tmp_path: Path, monkeypatch, capsys) -> None:
    """Broken settings exit 2."""
    _write(tmp_path, {**APP, "pyproject.toml": '[tool.seams.plan]\nvague_names = "utils"\n',
                      "seams.plan.toml": _plan(("steps", "Runs the steps.", ALL))})

    code, _, err = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.TOOL_ERROR
    assert "vague_names must be a list of strings" in err[0]


# Criterion 4. allow_vague = true accepts that one module's name, and --check lists every allowed name.

def test_allow_vague_accepts_that_module_only_and_is_listed(tmp_path: Path, monkeypatch, capsys) -> None:
    """utils allowed does not allow string_utils, and the allowed names are listed."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("utils", "Runs the first step.", ["app.py::first"], True),
        ("string_utils", "Runs the second step.", ["app.py::second"]),
        ("misc", "Holds the shapes.", ["app.py::Third"], True),
    )})

    code, out, err = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.PROBLEMS_FOUND
    assert [line.split(" is refused")[0] for line in out if "is refused" in line] == ["Module string_utils"]
    assert not any(line.startswith(("Module utils ", "Module misc ")) for line in out)
    assert "Allowed vague names are utils, misc." in err


def test_allowed_names_are_listed_beside_the_success_line(tmp_path: Path, monkeypatch, capsys) -> None:
    """A valid plan keeps its one success line on stdout and lists the allowed name on stderr."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(("utils", "Runs the steps.", ALL, True))})

    code, out, err = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.CLEAN
    assert len(out) == 1 and out[0].startswith("The plan is valid.")
    assert err == ["Allowed vague names are utils."]


def test_no_allowed_line_when_nothing_is_allowed(tmp_path: Path, monkeypatch, capsys) -> None:
    """The allowed-names line appears only when the plan allows a vague name."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(("steps", "Runs the steps.", ALL))})

    code, _, err = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.CLEAN
    assert err == []


def test_allow_vague_must_be_true_or_false(tmp_path: Path, monkeypatch, capsys) -> None:
    """A malformed allowance is a broken plan file and exits 2."""
    plan = _plan(("utils", "Runs the steps.", ALL)) + 'allow_vague = "yes"\n'
    _write(tmp_path, {**APP, "seams.plan.toml": plan})

    code, _, err = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert code is ExitCode.TOOL_ERROR
    assert "allow_vague" in err[0]


# Criterion 5. The refusal names the module, quotes its purpose and suggests a clear name, with no model call.

def test_refusal_quotes_the_purpose_and_suggests_a_name(tmp_path: Path, monkeypatch, capsys,
                                                        no_model_or_network) -> None:
    """The suggestion comes from the purpose line's words and is not itself vague."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(
        ("common", "Parses the config files and validates keys.", ALL),
    )})

    _, out, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert out[0] == ('Module common is refused because its name is vague. Its purpose line is "Parses the config '
                      'files and validates keys." Try the name config_files, or set allow_vague = true on this '
                      'module to keep it.')


def test_module_with_no_purpose_line_is_named_as_such(tmp_path: Path, monkeypatch, capsys) -> None:
    """An empty or blank purpose counts as none, and no name is suggested."""
    _write(tmp_path, {**APP, "seams.plan.toml": _plan(("utils", "   ", ALL))})

    _, out, _ = _run(tmp_path, monkeypatch, capsys, "plan", "--check")

    assert ("Module utils is refused because its name is vague. Module utils has no purpose line, so no other "
            "name can be suggested.") in out


def test_suggestion_skips_vague_and_stop_words() -> None:
    """Listed words, stop words and the leading verb never end up in a suggestion."""
    assert suggest_name("Shared helpers for the text layout.", DEFAULT_VAGUE_NAMES) == "text_layout"
    assert suggest_name("Parses config files and validates keys.", DEFAULT_VAGUE_NAMES) == "config_files"
    assert suggest_name("Common utils.", DEFAULT_VAGUE_NAMES) is None
    assert suggest_name("Import the class for a module.", DEFAULT_VAGUE_NAMES) == "module"


def test_refusal_says_when_no_clear_name_can_be_built() -> None:
    """A purpose made only of vague and stop words gets no suggestion, and the refusal says so."""
    [line] = refusals([Module("misc", "The common helpers.", ())], DEFAULT_VAGUE_NAMES)

    assert line == ('Module misc is refused because its name is vague. Its purpose line is "The common helpers." '
                    "No name that is not vague can be built from it.")


def test_every_suggestion_passes_the_rule_it_came_from() -> None:
    """Across many purposes, a suggestion is never vague under the list that produced it."""
    words = ("utils", "parses", "config")
    for purpose in ("Parses config files.", "Config utils for parsing.", "Reads files and writes them."):
        suggestion = suggest_name(purpose, words)
        assert suggestion is None or not is_vague(suggestion, words)


def _prediction_answer(prompt: str) -> str:
    """Answer the question-writing and guessing prompts of the plan's prediction with valid JSON."""
    if prompt.startswith("Write "):
        return '{"questions": [{"question": "Where does the number one come from?", "definition": "only"}]}'
    return '{"files": [1]}'
