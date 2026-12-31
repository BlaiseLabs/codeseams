"""Test the JavaScript and TypeScript mover and its proof on small cases the apply fixtures do not reach."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from codeseams.applying.apply import module_file, plan_moves
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.moves.move_files import MoveError
from codeseams.moves.move_js import js_suffix, move_js
from codeseams.moves.move_python import Move
from codeseams.planning.plan_check import Module
from codeseams.proving.proof_cycles import cycles, new_cycles
from codeseams.proving.proof_js import compare_js_imports, compare_js_trees, js_after, js_snapshot


@pytest.fixture
def node() -> str:
    """Return Node, or skip when this machine has none."""
    try:
        return find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")


def _write(root: Path, files: dict[str, str]) -> list[str]:
    """Write files and return their paths, sorted."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return sorted(files)


def _move(root: Path, files: list[str], target: str, *sources: tuple[str, tuple[str, ...]]) -> list[str]:
    """Move names into *target* with the JS mover and return the files it changed."""
    return move_js(root, files, Move("moved", "Holds the moved code.", target, tuple(sources)))


def _read(root: Path, name: str) -> str:
    """Return a file's text."""
    return (root / name).read_bytes().decode("utf-8")


def _commit(root: Path) -> None:
    """Commit every file in *root*, making it a repository first, so the proof can list the files git tracks."""
    first = [["init", "--quiet"]] if not (root / ".git").exists() else []
    for arguments in (*first, ["add", "--all"],
                      ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--quiet", "-m", "x"]):
        subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


def test_jsconfig_paths_alias_is_kept_and_resolves_to_the_moved_file(tmp_path: Path, node: str) -> None:
    """jsconfig.json paths count like tsconfig.json, so an aliased import keeps its alias."""
    files = _write(tmp_path, {
        "jsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"~/*": ["src/*"]}}}\n',
        "src/shop/till.js": "export function total() {\n  return 1;\n}\n\nexport function count() {\n  return 2;\n}\n",
        "src/app.js": 'import { count, total } from "~/shop/till";\n\nexport const both = [count(), total()];\n',
    })

    _move(tmp_path, files, "src/shop/sums.js", ("src/shop/till.js", ("total",)))

    assert _read(tmp_path, "src/app.js") == (
        'import { count } from "~/shop/till";\nimport { total } from "~/shop/sums";\n\n'
        "export const both = [count(), total()];\n")


def test_named_re_export_splits_and_a_star_with_new_names_lists_only_the_moved_ones(tmp_path: Path, node: str) -> None:
    """A barrel gets `export { x } from` the new file when `export *` from it would add names it never had."""
    files = _write(tmp_path, {
        "src/a.ts": "export const one = 1;\nexport const two = 2;\n",
        "src/b.ts": "export const own = 3;\n",
        "src/index.ts": 'export * from "./a";\nexport { one, two as deux } from "./a";\n',
    })

    _move(tmp_path, files, "src/b.ts", ("src/a.ts", ("one",)))

    assert _read(tmp_path, "src/index.ts") == (
        'export * from "./a";\nexport { one } from "./b";\nexport { two as deux } from "./a";\n'
        'export { one } from "./b";\n')
    assert _read(tmp_path, "src/b.ts") == "export const own = 3;\n\nexport const one = 1;\n"


def test_comments_and_formatting_outside_changed_lines_keep_their_bytes(tmp_path: Path, node: str) -> None:
    """Only the moved code and the import lines that pointed at it change. Odd spacing elsewhere stays."""
    files = _write(tmp_path, {
        "src/a.ts": "// Header.\r\n\r\nexport  function   keep( ) { return 1 }   // odd\r\n\r\n"
                    "/** Moves. */\r\nexport function go() {\r\n  return 2; // two\r\n}\r\n",
        "src/use.ts": "import {keep,go} from './a'   // both\r\nconst  x =  keep() + go()\r\nexport { x }\r\n",
    })

    _move(tmp_path, files, "src/b.ts", ("src/a.ts", ("go",)))

    assert _read(tmp_path, "src/a.ts") == (
        "// Header.\r\n\r\nexport  function   keep( ) { return 1 }   // odd\r\n\r\n"
        "// Names that moved to other modules. Old imports still find them here.\r\n"
        "export { go } from './b'\r\n")
    assert _read(tmp_path, "src/use.ts") == (
        "import {keep} from './a'   // both\r\nimport { go } from './b'\r\n"
        "const  x =  keep() + go()\r\nexport { x }\r\n")
    assert _read(tmp_path, "src/b.ts") == (
        "// Holds the moved code.\r\n\r\n/** Moves. */\r\nexport function go() {\r\n  return 2; // two\r\n}\r\n")


@pytest.mark.parametrize(("files", "names", "said"), [
    ({"src/a.js": "exports.go = function () {\n  return 1;\n};\n"}, ("go",),
     "src/a.js defines go with CommonJS exports. The mover does not move CommonJS code yet."),
    ({"src/a.js": "export default function go() {\n  return 1;\n}\n"}, ("go",),
     "src/a.js line 1 makes go the file's default export, and the mover does not move a default export yet."),
    ({"src/a.js": "export const go = 1, stay = 2;\n"}, ("go",),
     "src/a.js line 1 binds go and stay in one statement, but the plan puts them in different modules."),
    ({"src/a.js": 'import { base as root } from "./b.js";\n\nexport const go = root + 1;\n',
      "src/b.js": "export const base = 1;\n"}, ("go",),
     "src/a.js line 3 uses base as root, and the mover cannot give it its own name in src/b.js."),
])
def test_code_the_mover_cannot_carry_stops_it(tmp_path: Path, node: str, files: dict, names: tuple, said: str) -> None:
    """CommonJS, a default export, a split statement and a renamed import stop the mover with one sentence."""
    listed = _write(tmp_path, files)

    with pytest.raises(MoveError) as raised:
        _move(tmp_path, listed, "src/b.js", ("src/a.js", names))

    assert str(raised.value) == said


def test_module_file_takes_a_javascript_suffix_and_keeps_an_index_file() -> None:
    """A TS module is a .ts file, JSX makes it .tsx, and a module named after its folder stays in index.ts."""
    assert module_file(Module("pricing", "", ("src/catalog.ts::price", "src/old.js::tax"))) == "src/pricing.ts"
    assert module_file(Module("widgets", "", ("src/a.ts::one", "src/b.jsx::two"))) == "src/widgets.tsx"
    assert module_file(Module("money", "", ("src/money/index.ts::format",))) == "src/money/index.ts"
    assert js_suffix(["a.js", "b.mjs", "c.mjs"]) == ".mjs"


def test_a_module_that_mixes_python_and_javascript_is_refused() -> None:
    """One file cannot hold both languages, so the plan move is refused before anything moves."""
    with pytest.raises(MoveError, match="mixes Python with JavaScript or TypeScript definitions"):
        plan_moves([Module("both", "", ("app/core.py::run", "src/app.ts::run"))])


def _proof_project(root: Path) -> list[Move]:
    """Write and commit a small TS project, and return a move of `go` out of src/a.ts."""
    _write(root, {
        "src/a.ts": "export function go(value: number): number {\n  return value + 1;\n}\n\n"
                    "export function stay(): number {\n  return 0;\n}\n",
        "src/use.ts": 'import { go } from "./a";\n\nexport const result = go(1);\n',
    })
    _commit(root)
    return [Move("moved", "Holds go.", "src/b.ts", (("src/a.ts", ("go",)),))]


def test_js_syntax_tree_check_fails_on_a_one_token_change(tmp_path: Path, node: str) -> None:
    """The moved function compares equal, and a `+` turned into `-` makes it differ."""
    moves = _proof_project(tmp_path)
    before = js_snapshot(tmp_path, moves)
    move_js(tmp_path, ["src/a.ts", "src/use.ts"], moves[0])
    _commit(tmp_path)

    assert compare_js_trees(moves, before, js_after(tmp_path, moves)) == (1, [])

    moved = tmp_path / "src/b.ts"
    moved.write_text(moved.read_text(encoding="utf-8").replace("value + 1", "value - 1"), encoding="utf-8")
    assert compare_js_trees(moves, before, js_after(tmp_path, moves)) == (
        1, ["src/a.ts::go and src/b.ts::go have different syntax trees"])


def test_js_old_imports_check_fails_when_the_old_path_loses_a_name(tmp_path: Path, node: str) -> None:
    """The old path leads to the moved definition through the re-export, and dropping it breaks the check."""
    moves = _proof_project(tmp_path)
    before = js_snapshot(tmp_path, moves)
    move_js(tmp_path, ["src/a.ts", "src/use.ts"], moves[0])
    _commit(tmp_path)

    assert sorted(before.names) == [("src/a.ts", "go", "src/b.ts"), ("src/a.ts", "stay", "")]
    assert compare_js_imports(before, js_after(tmp_path, moves)) == []

    old = tmp_path / "src/a.ts"
    old.write_text(old.read_text(encoding="utf-8").replace('export { go } from "./b";\n', ""), encoding="utf-8")
    assert compare_js_imports(before, js_after(tmp_path, moves)) == ["src/a.ts no longer exports go"]


def test_js_cycles_count_real_imports_and_not_the_re_export_left_for_old_imports(tmp_path: Path, node: str) -> None:
    """The moved code imports what stayed, and the re-export back makes no cycle. A real import back does."""
    _write(tmp_path, {
        "src/a.ts": "export function base(): number {\n  return 1;\n}\n\n"
                    "export function go(): number {\n  return base() + 1;\n}\n",
    })
    _commit(tmp_path)
    moves = [Move("moved", "Holds go.", "src/b.ts", (("src/a.ts", ("go",)),))]
    before = cycles(js_snapshot(tmp_path, moves).loads)
    move_js(tmp_path, ["src/a.ts"], moves[0])
    _commit(tmp_path)

    assert 'import { base } from "./a";' in _read(tmp_path, "src/b.ts")
    assert new_cycles(before, js_after(tmp_path, moves).loads) == []

    old = tmp_path / "src/a.ts"
    old.write_text('import { go } from "./b";\n\nexport const twice = go;\n' + _read(tmp_path, "src/a.ts"),
                   encoding="utf-8")
    assert new_cycles(before, js_after(tmp_path, moves).loads) == [["src/a.ts", "src/b.ts"]]
