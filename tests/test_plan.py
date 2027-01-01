"""Test Python module planning without changing source code."""

from pathlib import Path

import tomllib

from codeseams.cli import run
from codeseams.exits import ExitCode
from codeseams.model_rules.settings import load_settings
from codeseams.planning.plan import _communities, build_plan, definitions_in


def _project(root: Path) -> None:
    """Write a small repository with every supported Python definition kind."""
    (root / "app.py").write_text(
        "value = 1\nleft, right = (2, 3)\n\n"
        "def first():\n    return value\n\n"
        "async def second():\n    return first()\n\n"
        "class Third:\n    pass\n"
    )


def _four_groups(root: Path) -> None:
    """Write four unrelated functions of 12 lines each, so no group is small enough to fold."""
    body = "".join(f"    step_{line} = {line}\n" for line in range(10))
    (root / "app.py").write_text("\n".join(f"def part_{index}():\n{body}    return 0\n" for index in range(4)))


def test_plan_covers_each_top_level_definition_once_and_respects_limit(tmp_path: Path) -> None:
    """Membership comes from definitions rather than a model response."""
    _project(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.seams]\nmax_module_lines = 4\n")
    settings = load_settings(tmp_path)

    plan, status = build_plan(tmp_path, settings, None, seed=9)

    assert status.startswith("No model")
    source = {item.identifier for item in definitions_in(tmp_path, settings)}
    members = [member for module in plan["module"] for member in module["members"]]
    assert set(members) == source
    assert len(members) == len(source)
    assert all(module["name"].startswith("unnamed_") and module["purpose"] == "" for module in plan["module"])


def test_a_definition_longer_than_the_limit_gets_a_module_of_its_own(tmp_path: Path) -> None:
    """Moving code cannot cut one long class, so the plan places it alone instead of stopping."""
    body = "".join(f"    step_{line} = {line}\n" for line in range(30))
    (tmp_path / "app.py").write_text(f"class Big:\n{body}\n\ndef small():\n    return Big\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[tool.seams]\nmax_module_lines = 10\n")

    plan, _ = build_plan(tmp_path, load_settings(tmp_path), None, seed=1)

    assert ["app.py::Big"] in [module["members"] for module in plan["module"]]


def test_plan_command_writes_documented_toml_and_preserves_source(tmp_path: Path, monkeypatch, capsys) -> None:
    """The command creates only its editable plan and refuses accidental replacement."""
    _project(tmp_path)
    original = (tmp_path / "app.py").read_bytes()
    monkeypatch.chdir(tmp_path)

    assert run(["plan", "--seed", "7"]) is ExitCode.CLEAN
    document = (tmp_path / "seams.plan.toml").read_text()
    parsed = tomllib.loads(document)

    assert document.startswith("# version")
    assert parsed["seed"] == 7
    assert len(parsed["module"]) == 1  # Every group is under 10 lines and shares app.py, so they fold together.
    assert (tmp_path / "app.py").read_bytes() == original
    before = (tmp_path / "seams.plan.toml").read_bytes()
    assert run(["plan"]) is ExitCode.TOOL_ERROR
    assert (tmp_path / "seams.plan.toml").read_bytes() == before
    assert "No model is configured." in capsys.readouterr().out


def test_model_can_label_but_cannot_change_membership(tmp_path: Path) -> None:
    """A model response supplies names and purposes only."""
    _four_groups(tmp_path)

    class Model:
        """Return deliberately invalid and duplicate labels."""

        name = "stub"

        def complete(self, *_: object, **__: object) -> str:
            return (
                '{"modules": [{"name": "good_name", "purpose": "Groups related code."}, '
                '{"name": "good_name", "purpose": "Two sentences. Not allowed."}, '
                '{"name": "class", "purpose": "Invalid name."}, '
                '{"name": "another_name", "purpose": "Another group."}]}'
            )

    settings = load_settings(tmp_path)
    plan, status = build_plan(tmp_path, settings, Model())

    assert status == "The model named and described the modules."
    assert plan["module"][0]["name"] == "good_name"
    assert plan["module"][0]["purpose"] == "Groups related code."
    assert all(member.startswith("app.py::") for module in plan["module"] for member in module["members"])
    assert len({module["name"] for module in plan["module"]}) == len(plan["module"])


def test_malformed_model_reply_cannot_drop_members_or_claim_success(tmp_path: Path) -> None:
    """A model controls labels only, even when it returns too few labels."""
    _four_groups(tmp_path)

    class Model:
        name = "short-reply"

        def complete(self, *_: object, **__: object) -> str:
            return '{"modules": [{"name": "only_one", "purpose": "Only one label."}]}'

    settings = load_settings(tmp_path)
    expected = [item.identifier for item in definitions_in(tmp_path, settings)]
    plan, status = build_plan(tmp_path, settings, Model())

    assert status == ('The plan model gave no usable names after 2 calls. The "modules" list must hold 4 items, '
                      "one for each module in order, but it holds 1. Modules are unnamed and have empty purposes.")
    assert sorted(member for module in plan["module"] for member in module["members"]) == sorted(expected)
    assert all(module["name"].startswith("unnamed_") for module in plan["module"])


def test_repeated_and_conditional_module_bindings_have_unique_members(tmp_path: Path) -> None:
    """Distinct source bindings retain stable, unique identifiers."""
    (tmp_path / "app.py").write_text(
        "from elsewhere import value\n"
        "reexport = value\n"
        "def f(): pass\n"
        "def f(): pass\n"
        "x = 1\nx = 2\n"
        "if True:\n    def conditional(): pass\n"
    )
    settings = load_settings(tmp_path)

    members = [item.identifier for item in definitions_in(tmp_path, settings)]

    assert members == [
        "app.py::f@3", "app.py::f@4", "app.py::x@5", "app.py::x@6", "app.py::conditional",
    ]
    assert len(members) == len(set(members))


def test_dependencies_are_file_scoped_and_follow_explicit_imports(tmp_path: Path) -> None:
    """Only an import, not a shared spelling, can create a cross-file edge."""
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "a.py").write_text("def helper():\n    pass\n\ndef main():\n    return helper()\n")
    (package / "b.py").write_text("def helper():\n    pass\n")
    (package / "user.py").write_text("from .a import helper\n\ndef user():\n    return helper()\n")

    definitions = {item.identifier: item for item in definitions_in(tmp_path, load_settings(tmp_path))}

    assert definitions["pkg/a.py::main"].uses == frozenset({"pkg/a.py::helper"})
    assert definitions["pkg/user.py::user"].uses == frozenset({"pkg/a.py::helper"})
    assert definitions["pkg/b.py::helper"].uses == frozenset()


def test_dependencies_follow_absolute_submodule_and_src_imports(tmp_path: Path) -> None:
    """Internal imports resolve through absolute, package, and src-layout roots."""
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "a.py").write_text("def main():\n    pass\n")
    (package / "b.py").write_text("def other():\n    pass\n")
    (package / "c.py").write_text(
        "from pkg.b import other\nfrom . import a\nfrom pkg import a as absolute_a\n"
        "import pkg.a as named_a\n\n"
        "def run():\n    other()\n    a.main()\n    absolute_a.main()\n    named_a.main()\n"
    )
    source = tmp_path / "src" / "codeseams"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("")
    (source / "tool.py").write_text("def helper():\n    pass\n")
    (tmp_path / "user.py").write_text(
        "from codeseams.tool import helper\n\ndef use():\n    helper()\n"
    )

    definitions = {item.identifier: item for item in definitions_in(tmp_path, load_settings(tmp_path))}

    assert definitions["pkg/c.py::run"].uses == frozenset({
        "pkg/a.py::main", "pkg/b.py::other",
    })
    assert definitions["user.py::use"].uses == frozenset({"src/codeseams/tool.py::helper"})


def test_files_tools_load_by_path_stay_out_of_the_plan(tmp_path: Path) -> None:
    """setup.py, conftest.py, docs/conf.py and migration files run by path, so nothing moves out of or beside them."""
    for name in ("setup.py", "docs/conf.py", "alembic/versions/001_start.py", "app/migrations/0001_initial.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def run():\n    return 1\n", encoding="utf-8")
    (tmp_path / "app/__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "app/jobs.py").write_text("def job():\n    return 1\n", encoding="utf-8")

    found = [item.identifier for item in definitions_in(tmp_path, load_settings(tmp_path))]

    assert found == ["app/jobs.py::job"]


def test_two_tied_merges_start_with_the_first_definitions() -> None:
    """In a chain of four every first merge but the middle one ties, and the earliest pair goes first."""
    assert _communities([{1}, {0, 2}, {1, 3}, {2}]) == [[0, 1], [2, 3]]
    assert _communities([set(), {2}, {1}]) == [[0], [1, 2]]


def test_a_project_with_thousands_of_definitions_is_grouped() -> None:
    """Every merge used to look at every pair of groups again, which took most of an hour on a project this size."""
    clusters, size = 400, 5
    neighbours = [{other for other in range(start, start + size) if other != index}
                  for start in range(0, clusters * size, size) for index in range(start, start + size)]

    assert _communities(neighbours) == [list(range(start, start + size)) for start in range(0, clusters * size, size)]
