"""seams folders suggests subfolders and says honestly which could stand alone."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.folder_sorting.folders import _problem, crowded_folders


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "lib").mkdir()
    for name, text in {"add.ts": "export const add = 1;\n", "sum.ts": "import { add } from './add';\nexport const sum = add;\n",
                       "read.ts": "import { sum } from './sum';\nexport const read = sum;\n"}.items():
        (tmp_path / "lib" / name).write_text(text)
    model = tmp_path / "model.py"
    model.write_text("print('{\"groups\":[{\"folder\":\"maths\",\"purpose\":\"Adds.\",\"files\":[1,3]},{\"folder\":\"reading\",\"purpose\":\"Reads.\",\"files\":[2]}]}')\n")
    (tmp_path / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {str(model)!r}]\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_groups_say_what_they_need_and_nothing_moves(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["folders", "lib"]) == 0
    shown = capsys.readouterr().out
    assert "lib/maths, 2 files" in shown
    assert "Could stand alone today. It needs nothing else here, and 1 other file uses it." in shown
    assert "It still needs lib/sum.ts" in shown
    assert sorted(path.name for path in (project / "lib").iterdir()) == ["add.ts", "read.ts", "sum.ts"]


def test_a_project_with_no_crowded_folder_needs_no_model(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (project / "seams.toml").unlink()
    assert main(["folders"]) == 0
    assert "nothing to sort" in capsys.readouterr().out


def test_vague_doubled_and_unknown_answers_are_sent_back() -> None:
    assert "clear folder name" in _problem({"groups": [{"folder": "utils", "files": [1]}]}, 2)
    assert "two groups" in _problem({"groups": [{"folder": "a", "files": [1]}, {"folder": "b", "files": [1]}]}, 2)
    assert "no file 3" in _problem({"groups": [{"folder": "a", "files": [3]}]}, 2)
    assert _problem({"groups": [{"folder": "a", "files": [1, 2]}]}, 2) is None


def test_only_full_folders_count_as_crowded() -> None:
    assert crowded_folders([f"a/{number}.py" for number in range(40)] + [f"b/{number}.py" for number in range(39)]) == [("a", 40)]
