"""Test model-free Python structure facts."""

import ast
from pathlib import Path

from codeseams.model_rules.settings import load_settings
from codeseams.scoring.structure import VAGUE_NAMES, cognitive_complexity, collect_facts


def _function(source: str) -> ast.FunctionDef:
    """Parse and return the function in a short source sample."""
    return ast.parse(source).body[0]  # type: ignore[return-value]


def test_cognitive_complexity_matches_known_control_flow_examples() -> None:
    """Nested flow, an elif, and boolean sequences have fixed scores."""
    assert cognitive_complexity(_function("def f():\n    return 1\n")) == 0
    assert cognitive_complexity(_function("def f(x):\n    if x:\n        return x\n")) == 1
    assert cognitive_complexity(_function("def f(x):\n    for n in x:\n        if n:\n            return n\n")) == 3
    assert cognitive_complexity(
        _function("def f(x):\n    if x == 1:\n        return 1\n    elif x == 2:\n        return 2\n")
    ) == 2
    assert cognitive_complexity(_function("def f(a, b, c):\n    if a and b and c:\n        return 1\n")) == 2


def test_cognitive_complexity_counts_else_without_nesting_elif() -> None:
    """Else branches add one while elif branches do not add nesting."""
    assert cognitive_complexity(
        _function("def f(x):\n    if x:\n        return 1\n    else:\n        return 2\n")
    ) == 2
    assert cognitive_complexity(
        _function("def f(x):\n    if x == 1:\n        return 1\n    elif x == 2:\n        return 2\n    else:\n        return 3\n")
    ) == 3
    assert cognitive_complexity(
        _function("def f(values):\n    for value in values:\n        pass\n    else:\n        return None\n")
    ) == 2
    assert cognitive_complexity(
        _function(
            "def f(a, b, c):\n"
            "    if a:\n"
            "        if b:\n"
            "            return 1\n"
            "        elif c:\n"
            "            return 2\n"
        )
    ) == 4
    assert cognitive_complexity(
        _function(
            "def f(a, b, c):\n"
            "    if a:\n"
            "        return 1\n"
            "    elif b:\n"
            "        if c:\n"
            "            return 2\n"
        )
    ) == 4
    assert cognitive_complexity(
        _function(
            "def f(a, b, c, d):\n"
            "    if a:\n"
            "        return 1\n"
            "    elif b:\n"
            "        return 2\n"
            "    elif c:\n"
            "        if d:\n"
            "            return 3\n"
        )
    ) == 5
    assert cognitive_complexity(
        _function("def f(a, b, c):\n    return a and g(b and c)\n")
    ) == 2
    assert cognitive_complexity(
        _function(
            "def f(a, b):\n"
            "    if a:\n"
            "        return 1\n"
            "    else:\n"
            "        if b:\n"
            "            return 2\n"
        )
    ) == 4
    assert cognitive_complexity(
        _function("def get(self):\n    return self.cache.get('value')\n")
    ) == 0


def test_collect_facts_reports_physical_lines_and_structure_findings(tmp_path: Path) -> None:
    """Facts include comments and blanks, but leave conventional tests out."""
    (tmp_path / "utils.py").write_text(
        "# a comment\n\n"
        "def lengthy(value):\n"
        '    """not a module purpose."""\n'
        "    if value:\n"
        "        return value\n"
        "    return None\n"
    )
    (tmp_path / "described.py").write_text('"""One sentence purpose."""\n\nvalue = 1\n')
    (tmp_path / "test_example.py").write_text("x = 1\n")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.seams]\nmax_file_lines = 4\nmax_complexity = 0\nmax_function_lines = 3\n"
    )

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_lines"] == 10
    assert facts["largest_file"] == {"path": "utils.py", "lines": 7, "share_pct": 70.0}
    assert facts["files_over_line_limit"] == [{"path": "utils.py", "lines": 7}]
    assert facts["functions_over_complexity"][0]["function"] == "utils.py:lengthy"
    assert facts["functions_over_line_limit"][0]["lines"] == 5
    assert facts["files_without_purpose"] == ["utils.py"]
    assert facts["vague_module_names"] == ["utils.py"]
    assert "utils" in VAGUE_NAMES


def test_collect_facts_honours_configured_excludes_and_test_opt_in(tmp_path: Path) -> None:
    """Configured glob exclusions work alongside the test-file setting."""
    (tmp_path / "keep.py").write_text("x = 1\n")
    (tmp_path / "skip.py").write_text("x = 1\n")
    (tmp_path / "test_example.py").write_text("x = 1\n")
    (tmp_path / "pyproject.toml").write_text('[tool.seams]\nexclude = ["skip.py"]\ninclude_tests = true\n')

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_files"] == 2


def test_collect_facts_leaves_out_git_ignored_source(tmp_path: Path, monkeypatch) -> None:
    """Git's ignored-file rules are applied when a repository is available."""
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    (tmp_path / "ignored.py").write_text("x = 1\n")
    (tmp_path / "kept.py").write_text("x = 1\n")

    class Completed:
        """Stand in for Git's null-separated response."""

        stdout = b"ignored.py\0"

    monkeypatch.setattr("codeseams.source_files.subprocess.run", lambda *_, **__: Completed())

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_files"] == 1


def test_collect_facts_skips_virtual_environments_and_broken_source(tmp_path: Path) -> None:
    """Named and detected environments plus unparsable files cannot stop scoring."""
    (tmp_path / "good.py").write_text('"""Purpose."""\nvalue = 1\n')
    environment = tmp_path / "myenv"
    environment.mkdir()
    (environment / "pyvenv.cfg").write_text("home = /python\n")
    (environment / "package.py").write_text("value = 1\n")
    (tmp_path / "broken.py").write_text("def unfinished(:\n")
    (tmp_path / "bytes.py").write_bytes(b"\xff")

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_files"] == 1
    assert facts["source_lines"] == 2


def test_collect_facts_counts_form_feed_as_one_physical_line(tmp_path: Path) -> None:
    """A form feed is a character within a physical line, not a line ending."""
    (tmp_path / "one.py").write_text('"""Purpose."""\nvalue = "\\f"\nlast = 1')

    facts = collect_facts(tmp_path, load_settings(tmp_path))

    assert facts["source_lines"] == 3


def test_collect_facts_reads_static_fixture_repo() -> None:
    """A small fixture repository covers the command's normal scan path."""
    root = Path(__file__).parent / "fixtures" / "structure_facts"

    facts = collect_facts(root, load_settings(root))

    assert facts["source_files"] == 2
    assert facts["files_without_purpose"] == ["utils.py"]
    assert facts["vague_module_names"] == ["utils.py"]
