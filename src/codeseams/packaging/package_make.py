"""Make the package in a scratch worktree: move the code, declare its names, write shims and the workspace config."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import libcst as cst

from codeseams.moves.move_files import MoveError, dotted
from codeseams.moves.move_text import insert_imports, is_import
from codeseams.packaging.package_files import pyproject_text, readme_text, shim_text
from codeseams.packaging.package_spec import Spec
from codeseams.package_map.workspace_toml import WorkspaceError, add_member

UV_LOCK_TIMEOUT = 300


class PackageError(MoveError):
    """Making the package stopped part way. Apply rolls back as for a failed move."""


def make_package(work: Path, spec: Spec) -> None:
    """Make the package inside *work*. Nothing here publishes, uploads or asks a package registry."""
    old_modules = {path: _old_module(spec, path) for path in spec.shims()}
    _move_code(work, spec)
    for path in spec.files:
        if path.endswith(".py"):
            _rename_imports(work / spec.new_path(path), spec)
    _declare(work / spec.source / "__init__.py", spec)
    for path, old_module in old_modules.items():
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(shim_text(old_module, spec.new_module(path)), encoding="utf-8")
    folder = work / spec.folder
    (folder / "pyproject.toml").write_text(pyproject_text(spec), encoding="utf-8")
    (folder / "README.md").write_text(readme_text(spec), encoding="utf-8")
    _join_workspace(work, spec)
    if spec.lock:
        _lock(work)


def _old_module(spec: Spec, path: str) -> str:
    """Return the dotted name an old file answers to, spelled from the module's own old name."""
    if not spec.directory:
        return spec.old_module
    rest = path[len(spec.candidate) + 1:].removesuffix(".py").removesuffix("__init__").strip("/")
    return ".".join([spec.old_module, *[part for part in rest.split("/") if part]])


def _move_code(work: Path, spec: Spec) -> None:
    """Move the module file, or the whole module folder, into the package's src folder."""
    source = work / spec.candidate
    target = work / spec.source
    if target.exists():
        raise PackageError(f"{spec.source} already exists, so the module cannot move there.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if spec.directory:
        shutil.move(str(source), str(target))
    else:
        target.mkdir()
        shutil.move(str(source), str(target / "__init__.py"))


def _rename_imports(path: Path, spec: Spec) -> None:
    """Point imports of the module's old names inside the moved code at the package's name."""
    module = cst.parse_module(path.read_bytes())
    changed = module.visit(_Renamer(spec.old_names, spec.import_name))
    if changed.code != module.code:
        path.write_bytes(changed.bytes)


class _Renamer(cst.CSTTransformer):
    """Rename absolute imports of the old module, such as shop.money.parts, to the package, such as shop_money.parts."""

    def __init__(self, old_names: tuple[str, ...], new_name: str) -> None:
        super().__init__()
        self.old_names = old_names
        self.new_name = new_name

    def _renamed(self, name: str) -> str | None:
        """Return the new spelling of a dotted name, or None when it is not under an old name."""
        for old in self.old_names:
            if name == old or name.startswith(old + "."):
                return self.new_name + name[len(old):]
        return None

    def leave_ImportFrom(self, original: cst.ImportFrom, updated: cst.ImportFrom) -> cst.ImportFrom:
        """Rename `from old.x import y`."""
        if updated.relative or updated.module is None:
            return updated
        new = self._renamed(dotted(updated.module))
        return updated.with_changes(module=cst.parse_expression(new)) if new else updated

    def leave_Import(self, original: cst.Import, updated: cst.Import) -> cst.Import:
        """Rename `import old.x as y`. Apply refused `import old.x` with no alias before it started."""
        names = []
        for alias in updated.names:
            new = self._renamed(dotted(alias.name))
            names.append(alias.with_changes(name=cst.parse_expression(new)) if new else alias)
        return updated.with_changes(names=names)


def _declare(path: Path, spec: Spec) -> None:
    """Bind every public name in the package's __init__.py and list them, and only them, in __all__."""
    module = cst.parse_module(path.read_bytes())
    body = [statement for statement in module.body if not _sets_all(statement)]
    body = insert_imports(body, list(spec.bindings))
    names = ", ".join(f'"{name}"' for name in spec.names)
    declared = cst.parse_statement(f"__all__ = [{names}]\n").with_changes(leading_lines=[cst.EmptyLine()])
    index = next((position for position, statement in enumerate(body)
                  if position and not is_import(statement) or not position and not _leading(statement)), len(body))
    after = body[index:]
    if after and not after[0].leading_lines:
        after[0] = after[0].with_changes(leading_lines=[cst.EmptyLine(), cst.EmptyLine()])
    path.write_bytes(module.with_changes(body=[*body[:index], declared, *after]).bytes)


def _leading(statement: cst.CSTNode) -> bool:
    """Say whether the first statement of a module is its docstring or an import."""
    return is_import(statement) or (isinstance(statement, cst.SimpleStatementLine) and len(statement.body) == 1
                                    and isinstance(statement.body[0], cst.Expr)
                                    and isinstance(statement.body[0].value, cst.SimpleString))


def _sets_all(statement: cst.CSTNode) -> bool:
    """Say whether a top-level statement assigns or extends __all__."""
    if not isinstance(statement, cst.SimpleStatementLine):
        return False
    for small in statement.body:
        targets = []
        if isinstance(small, cst.Assign):
            targets = [item.target for item in small.targets]
        elif isinstance(small, (cst.AnnAssign, cst.AugAssign)):
            targets = [small.target]
        if any(isinstance(target, cst.Name) and target.value == "__all__" for target in targets):
            return True
    return False


def _join_workspace(work: Path, spec: Spec) -> None:
    """List the package in the root's uv workspace and, in a project root, depend on it."""
    path = work / "pyproject.toml"
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        path.write_text(add_member(text, spec.folder, spec.dist), encoding="utf-8")
    except WorkspaceError as error:
        raise PackageError(f"{error} The package was not made.") from error


def _lock(work: Path) -> None:
    """Update uv.lock offline, so the lock file matches the new workspace. No registry is asked."""
    try:
        done = subprocess.run(["uv", "lock", "--offline", "--no-progress"], cwd=work, capture_output=True,
                              encoding="utf-8", timeout=UV_LOCK_TIMEOUT, check=False, env=_uv_environment())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PackageError(f"uv lock --offline could not run ({error}).") from error
    if done.returncode != 0:
        said = done.stderr.strip().splitlines()
        raise PackageError(f"uv lock --offline could not update uv.lock. {said[-1] if said else ''}".rstrip()
                           + " Seams never fetches packages during apply.")


def _uv_environment() -> dict[str, str]:
    """Return the environment for uv, offline and without another project's virtual environment."""
    environment = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    environment["UV_OFFLINE"] = "1"
    return environment
