"""seams folders --move moves files with their tests, changes module paths only and leaves what it can't follow."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.folder_sorting.folder_move import Project, _only_paths, plan_folders
from codeseams.js_files.js_helper import HelperError, find_node

FILES = {
    "lib/add.ts": "// é 🎉 before the import, so places are counted as JavaScript counts them\nimport { one } from '../base';\nexport const add = (n: number) => n + one;\n",
    "lib/add.test.ts": "import { add } from './add';\nimport { read } from '@/read';\nvi.mock('./read', () => ({}));\ntest('adds', () => add(read));\n",
    "lib/__snapshots__/add.test.ts.snap": "// Jest Snapshot v1\n",
    "lib/read.ts": "import { add } from \"./add\";\nexport type Sum = import('./add').Sum;\nexport const read = add(1);\n",
    "lib/named.ts": "export const named = 1;\n",
    "lib/places.ts": "export const here = __dirname;\n",
    "lib/index.ts": "export * from './add';\nexport * from './read';\n",
    "base.ts": "export const one = 1;\n",
    "main.ts": "import { add } from './lib/add';\nimport all from './lib';\nconst later = () => import('@/read');\n",
    "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["lib/*"]}}}\n',
    "package.json": '{"scripts": {"go": "node lib/named.ts"}}\n',
    "NOTES.md": "See lib/add.ts\n",
}
GROUPS = [{"folder": "lib", "groups": [{"folder": "lib/maths", "files": ["lib/add.ts", "lib/named.ts", "lib/places.ts", "lib/index.ts"]},
                                       {"folder": "lib/reading", "files": ["lib/read.ts", "lib/add.test.ts"]}]}]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    try:
        find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    for name, text in FILES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    answer = {"groups": [{"folder": "maths", "purpose": "Adds.", "files": [1, 2, 3, 4]}, {"folder": "reading", "purpose": "Reads.", "files": [5]}]}
    (tmp_path / "model.py").write_text(f"print({json.dumps(answer)!r})\n")
    (tmp_path / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {str(tmp_path / 'model.py')!r}]\n")
    for command in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_a_test_follows_its_file_and_what_cannot_be_followed_stays_with_a_reason(project: Path) -> None:
    plan = plan_folders(Project(project), GROUPS)
    assert plan.moves == {"lib/add.ts": "lib/maths/add.ts", "lib/add.test.ts": "lib/maths/add.test.ts", "lib/read.ts": "lib/reading/read.ts",
                          "lib/__snapshots__/add.test.ts.snap": "lib/maths/__snapshots__/add.test.ts.snap"}
    assert plan.stays["lib/named.ts"] == "package.json names it by its path"
    assert "own place on disk" in plan.stays["lib/places.ts"] and "index file" in plan.stays["lib/index.ts"]
    assert plan.documents == ["NOTES.md"]


def test_the_move_changes_paths_only_lists_the_test_ones_and_can_be_undone(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["folders", "lib", "--move", "--tests", "git --version"]) == 0
    shown = capsys.readouterr().out
    assert "CHANGED IN TESTS, 2 paths in 1 file and nothing else" in shown
    assert "lib/maths/add.test.ts  @/read is now @/reading/read" in shown and "./read is now ../reading/read (a mock)" in shown
    assert "// é 🎉" in (project / "lib/maths/add.ts").read_text() and "'../../base'" in (project / "lib/maths/add.ts").read_text()
    test = (project / "lib/maths/add.test.ts").read_text()
    assert "from './add'" in test and "vi.mock('../reading/read'" in test
    assert (project / "lib/index.ts").read_text() == "export * from './maths/add';\nexport * from './reading/read';\n"
    assert "import('@/reading/read')" in (project / "main.ts").read_text() and "'./lib'" in (project / "main.ts").read_text()
    assert "import(\"../maths/add\")" in (project / "lib/reading/read.ts").read_text().replace("'", '"')
    assert main(["undo"]) == 0
    assert (project / "lib/add.test.ts").read_text() == FILES["lib/add.test.ts"]


def test_the_check_catches_a_lost_import_and_any_other_edit(project: Path) -> None:
    before = Project(project)
    start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True, check=True).stdout.strip()
    plan = plan_folders(before, GROUPS)
    plan.moves = {}
    (project / "main.ts").write_text(FILES["main.ts"].replace("./lib/add", "./lib/gone"))
    (project / "base.ts").write_text("export const one = 2;\n")
    found = _only_paths(project, start, before, plan)
    assert found.status == "fail"
    assert "main.ts no longer finds ./lib/add" in found.evidence and "base.ts changed in more than its paths" in found.evidence


def test_a_path_built_while_running_holds_only_the_files_it_could_mean(project: Path) -> None:
    (project / "main.ts").write_text("export const load = (name: string) => import(`./lib/${name}d.js`);\n")
    plan = plan_folders(Project(project), GROUPS)
    assert "main.ts may load it by a path it builds" in plan.stays["lib/add.ts"] and "lib/read.ts" in plan.stays
    (project / "main.ts").write_text("export const load = (name: string) => import('./lib/' + name + 'dd');\n")
    plan = plan_folders(Project(project), GROUPS)
    assert "lib/add.ts" in plan.stays and "lib/read.ts" in plan.moves


def test_a_file_whose_compiled_copy_is_loaded_stays(project: Path) -> None:
    (project / "main.ts").write_text("import { read } from './dist/lib/read.js';\n")
    plan = plan_folders(Project(project), GROUPS)
    assert plan.stays["lib/read.ts"] == "main.ts names it by its path" and "lib/add.ts" in plan.moves


def test_files_a_framework_turns_into_pages_stay(project: Path) -> None:
    pages = [{"folder": "app/lib", "groups": [{"folder": "app/lib/a", "files": ["app/lib/x.ts"]}]}]
    assert not plan_folders(Project(project), pages).moves


def test_a_failing_test_leaves_the_branch_as_it_was(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["folders", "lib", "--move", "--tests", "git show HEAD:lib/add.ts"]) == 1
    assert (project / "lib/add.ts").is_file() and "kept on branch" in capsys.readouterr().err
