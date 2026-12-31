"""seams split on a whole project and on a link, and the promise that a link runs nothing on its own."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from codeseams.cli import run as main
from codeseams.split.link import Link, fetch, read_link
from codeseams.split.reasons import SplitRefused
from codeseams.split.tests_guess import guess_tests


def _git(root: Path, *words: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *words], cwd=root, check=True, capture_output=True)


def _class(name: str, methods: int) -> str:
    body = "".join(f"  step{number}(value: number) {{\n" + "    value += 1;\n" * 60 + "    return value;\n  }\n" for number in range(methods))
    return f"export class {name} {{\n{body}}}\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project with one big class, one big function and a settings file that would leave a mark if it were obeyed."""
    root = tmp_path / "far" / "demo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "store.ts").write_text(_class("Store", 20))
    (root / "src" / "page.ts").write_text("export function page() {\n" + "  console.log(1);\n" * 1100 + "}\n")
    (root / "src" / "store.test.ts").write_text("import { Store } from './store';\nnew Store();\n")
    (root / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    (root / "seams.toml").write_text(f"[proof]\ntest_command = 'touch {tmp_path / 'ran'}'\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    return root


@pytest.fixture
def linked(project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Stand in the shoes of someone with a link. Git reads the local project when asked for the address."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{project.parent.as_uri()}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/owner/")
    _git(project.parent, "clone", "-q", "--bare", str(project), str(project.parent / "demo.git"))
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    return here


@pytest.mark.parametrize(("text", "expected"), [
    ("https://github.com/o/p", Link("https://github.com/o/p.git", "p")),
    ("github.com/o/p.git", Link("https://github.com/o/p.git", "p")),
    ("https://github.com/o/p/tree/feat/x", Link("https://github.com/o/p.git", "p", "feat/x")),
    ("https://github.com/o/p/blob/main/src/a.ts#L3", Link("https://github.com/o/p.git", "p", "main", "src/a.ts")),
    ("git@github.com:o/p.git", Link("git@github.com:o/p.git", "p")),
    ("src/app/store.ts", None),
    ("store.ts", None),
])
def test_a_link_is_told_apart_from_a_path(text: str, expected: Link | None) -> None:
    assert read_link(text) == expected


@pytest.mark.parametrize("text", ["https://me:secret@github.com/o/p", "http://github.com/o/p", "file:///etc/x", "https://github.com/o",
                                  "https://github.com/o/--upload-pack=x", "https://github.com/o/.."])
def test_a_link_that_is_not_safe_or_not_a_project_is_refused(text: str) -> None:
    with pytest.raises(SplitRefused):
        read_link(text)


def test_a_link_reports_and_runs_nothing_the_project_asks_for(linked: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["split", "https://github.com/owner/demo"]) == 0
    shown = capsys.readouterr().out
    assert "src/store.ts, split it" in shown
    assert "src/page.ts, mostly very long functions" in shown
    assert "npm test" in shown
    assert not (tmp_path / "ran").exists()
    branches = subprocess.run(["git", "branch"], cwd=linked / "demo", capture_output=True, text=True, check=True).stdout
    assert "seams/" not in branches


def test_a_second_run_uses_the_copy_and_another_folder_is_never_overwritten(linked: Path) -> None:
    link = read_link("https://github.com/owner/demo")
    assert fetch(link, linked)[1] is True
    (linked / "demo" / "mine.txt").write_text("kept")
    assert fetch(link, linked)[1] is False
    assert (linked / "demo" / "mine.txt").read_text() == "kept"
    with pytest.raises(SplitRefused):
        fetch(Link("https://github.com/other/demo.git", "demo"), linked)


def test_the_whole_project_report_keeps_to_a_folder_and_lists_as_json(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(project)
    assert main(["split", "--report", "--json"]) == 0
    big = json.loads(capsys.readouterr().out)["big"]
    assert [row["file"] for row in big] == ["src/store.ts", "src/page.ts"]
    (project / "lib").mkdir()
    assert main(["split", "lib", "--report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["big"] == []


def test_the_tests_are_worked_out_from_the_project(tmp_path: Path) -> None:
    assert guess_tests(tmp_path, True) == guess_tests(tmp_path, False) == ""
    (tmp_path / "package.json").write_text('{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    assert guess_tests(tmp_path, True) == ""
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    assert guess_tests(tmp_path, True) == "npm test"
    (tmp_path / "pnpm-lock.yaml").write_text("")
    assert guess_tests(tmp_path, True) == "pnpm test"
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("")
    assert guess_tests(tmp_path, False) == "python -m pytest -q"


def _model(tmp_path: Path) -> str:
    """A stand-in model that puts every method it is shown into two groups."""
    script = tmp_path / "model.py"
    script.write_text(
        "import json, re, sys\n"
        "names = sorted(set(re.findall(r'\\bstep\\d+\\b', sys.stdin.read())))\n"
        "half = len(names) // 2\n"
        "print(json.dumps({'parts': [{'name': 'First', 'module': 'first', 'purpose': 'one', 'methods': names[:half]},"
        " {'name': 'Second', 'module': 'second', 'purpose': 'two', 'methods': names[half:]}]}))\n")
    return str(script)


@pytest.mark.skipif(os.name == "nt", reason="uses a shell command as the test")
def test_every_file_worth_it_is_split_on_one_branch_with_a_commit_each(project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    import sys

    (project / "src" / "cart.ts").write_text(_class("Cart", 20))
    count = tmp_path / "count"
    (project / "seams.toml").write_text(
        f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {_model(tmp_path)!r}]\n"
        f"[proof]\ntest_command = 'echo x >> {count}'\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "second class")
    monkeypatch.chdir(project)
    code = main(["split"])
    shown = capsys.readouterr()
    assert code == 0, shown
    assert "Split 2 of 2 files" in shown.out
    log = subprocess.run(["git", "log", "--format=%s", "main..HEAD"], cwd=project, capture_output=True, text=True, check=True).stdout
    assert len(log.splitlines()) == 2
    branches = subprocess.run(["git", "branch", "--list", "seams/*"], cwd=project, capture_output=True, text=True, check=True).stdout
    assert len(branches.splitlines()) == 1
    assert count.read_text().count("x") == 3  # once for the start and once after each file


def test_a_long_function_comes_with_a_map_of_its_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    inner = "  const save = () => {\n" + "    console.log(1);\n" * 20 + "  };\n"
    (tmp_path / "page.ts").write_text("export function page() {\n" + "  console.log(1);\n" * 400 + inner + "  save();\n}\n")
    (tmp_path / "job.py").write_text("def job():\n" + "    print(1)\n" * 400 + "    def step():\n" + "        print(2)\n" * 12 + "    step()\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    monkeypatch.chdir(tmp_path)
    assert main(["split", "page.ts"]) == 0
    assert "line    402  save, 22 lines" in capsys.readouterr().out
    assert main(["split", "job.py"]) == 0
    assert "line    402  step, 13 lines" in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="uses a shell command as the test")
def test_a_token_limit_reached_half_way_keeps_the_files_already_split(project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """Each file is proven and committed on its own, so what is done stays, and the exit code still says it stopped."""
    import sys

    from codeseams.model_rules.spend import Meter, TokenLimitReached

    (project / "src" / "cart.ts").write_text(_class("Cart", 20))
    (project / "seams.toml").write_text(
        f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {_model(tmp_path)!r}]\n[proof]\ntest_command = 'true'\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "second class")
    monkeypatch.chdir(project)
    hold, calls = Meter.hold, []

    def only_once(self: Meter, messages: list, options: dict) -> tuple[int, dict]:
        calls.append(1)
        if len(calls) > 1:
            raise TokenLimitReached("tokens_per_day", 900, 800, 500)
        return hold(self, messages, options)

    monkeypatch.setattr(Meter, "hold", only_once)
    code = main(["split"])
    shown = capsys.readouterr()
    assert code == 3, shown.out
    assert "Stopped at your token limit" in shown.out and "Split 1 of 1 files" in shown.out
    assert "as it was at the start" not in shown.out + shown.err and "crashed" not in shown.out
    branches = subprocess.run(["git", "branch", "--list", "seams/*"], cwd=project, capture_output=True, text=True, check=True).stdout
    assert len(branches.splitlines()) == 1 and "failed" not in branches


@pytest.mark.skipif(os.name == "nt", reason="uses a shell command as the test")
def test_a_limit_reached_in_the_first_file_leaves_the_branch_and_no_other(project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                          capsys: pytest.CaptureFixture[str]) -> None:
    import sys

    from codeseams.model_rules.spend import Meter

    (project / "seams.toml").write_text(
        f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {_model(tmp_path)!r}]\n[proof]\ntest_command = 'true'\n"
        "[limits]\ntokens_per_run = 700\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "limit")
    monkeypatch.chdir(project)
    monkeypatch.setattr(Meter, "refuse_job", lambda self, tokens: None)  # as if the estimate had been too low
    assert main(["split", "src/store.ts"]) == 3
    shown = capsys.readouterr()
    assert "Stopped at your token limit" in shown.err and "Your branch is as it was at the start." in shown.err
    branches = subprocess.run(["git", "branch"], cwd=project, capture_output=True, text=True, check=True).stdout
    assert branches.split() == ["*", "main"]


def test_estimating_a_whole_project_changes_nothing_and_needs_no_clean_tree(project: Path, monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import sys

    (project / "seams.toml").write_text(f"[model]\nprovider = 'command'\nargv = [{sys.executable!r}, {_model(tmp_path)!r}]\n")
    before = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=project, capture_output=True, text=True, check=True).stdout
    monkeypatch.chdir(project)
    assert main(["split", "--estimate"]) == 0
    out = capsys.readouterr().out
    assert "Estimate. 1 call to command/" in out and "Nothing was sent to a model." in out
    after = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=project, capture_output=True, text=True, check=True).stdout
    assert before == after and "seams.toml" in before
