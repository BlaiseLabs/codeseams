"""The proof must run the changed copy, even when an install points imports at the developer's own folder."""

from __future__ import annotations

import subprocess
import sys
import venv
from pathlib import Path

import pytest

from codeseams.applying.apply import ApplyFailed, _link_installed, apply_moves, git, git_commit
from codeseams.proving.proof import ProofSettings, import_roots


def _git(root: Path, *words: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *words], cwd=root, check=True, capture_output=True)


def test_an_editable_install_does_not_hide_broken_code(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "src" / "shop").mkdir(parents=True)
    (root / "src" / "shop" / "__init__.py").write_text("PRICE = 7\n")
    (root / ".gitignore").write_text(".venv\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    venv.create(root / ".venv", with_pip=False, symlinks=sys.platform != "win32")
    python = next(path for path in (root / ".venv" / "bin" / "python", root / ".venv" / "Scripts" / "python.exe") if path.exists())
    packages = subprocess.run([str(python), "-c", "import site; print(site.getsitepackages()[-1])"], capture_output=True, text=True, check=True)
    (Path(packages.stdout.strip()) / "shop.pth").write_text(f"{root / 'src'}\n")  # what pip install -e writes

    def broken(work: Path, branch: str, report: object) -> None:
        (work / "src" / "shop" / "__init__.py").write_text("PRICE = 8\n")
        git(work, "add", "-A")
        git_commit(work, report, "-m", "broken")

    config = ProofSettings([str(python), "-c", "import shop; assert shop.PRICE == 7"], python=str(python))
    with pytest.raises(ApplyFailed) as caught:
        apply_moves(root, [], config, change=broken, skip=frozenset({"cycles", "syntax trees", "old imports"}))
    assert caught.value.proof.failed() == ["tests"]


def test_import_roots_cover_src_and_nested_packages(tmp_path: Path) -> None:
    for name in ("src/shop/__init__.py", "src/shop/inner/__init__.py", "tools/kit/src/kit/__init__.py"):
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text("")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    assert import_roots(tmp_path) == ["src", ".", "tools/kit/src"]


@pytest.mark.skipif(sys.platform == "win32", reason="makes symlinks")
def test_a_monorepo_link_leads_to_the_scratch_copy(tmp_path: Path) -> None:
    root, work = tmp_path / "root", tmp_path / "work"
    for top in (root, work):
        (top / "packages" / "ui").mkdir(parents=True)
    (root / "node_modules" / "@shop").mkdir(parents=True)
    (root / "node_modules" / "left-pad").mkdir()
    (root / "node_modules" / "@shop" / "ui").symlink_to("../../packages/ui", target_is_directory=True)
    _link_installed(root, work)
    assert (work / "node_modules" / "@shop" / "ui").resolve() == (work / "packages" / "ui").resolve()
    assert (work / "node_modules" / "left-pad").resolve() == (root / "node_modules" / "left-pad").resolve()
