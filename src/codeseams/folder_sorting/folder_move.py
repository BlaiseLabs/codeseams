"""Move the files of a crowded folder into the suggested subfolders, changing import paths and nothing else.

A file only moves when Seams can see everything that names it. One named in a config, a script or an ordinary string stays
where it is, with the reason. A test moves with the file it tests, and every path changed inside a test is listed.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codeseams.applying.apply import TRAILER, ApplyReport, apply_moves, git, git_commit
from codeseams.folder_sorting.folder_move_python import PythonProject, plan_python
from codeseams.folder_sorting.folder_move_python import differences as python_differences
from codeseams.folder_sorting.other_files import WORDS, read_other, read_text
from codeseams.js_files.js_helper import run_helper
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.proving.proof import Check, ProofSettings
from codeseams.source_files import is_js, is_test_path

ROUTED = {"app", "pages", "routes"}
_CODE = (".mts", ".cts")
_ENDINGS = (".js", ".mjs", ".ts", ".jsx", ".tsx")
_SKIP_STEPS = frozenset({"cycles", "syntax trees", "old imports"})


@dataclass
class FolderPlan:
    """What will move, what stays and why, and every path that changes."""

    moves: dict[str, str] = field(default_factory=dict)
    stays: dict[str, str] = field(default_factory=dict)
    edits: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    documents: list[str] = field(default_factory=list)
    added: dict[str, str] = field(default_factory=dict)

    def test_edits(self) -> list[dict[str, str]]:
        """Return each path changed inside a test."""
        return [{"file": self.moves.get(path, path), "from": item["text"], "to": item.get("shown", item["new"]), "kind": item["kind"]}
                for path, items in sorted(self.edits.items()) if is_test_path(Path(path)) for item in items]

    def as_json(self) -> dict[str, Any]:
        """Return the plan as plain data."""
        return {"moved": self.moves, "added": sorted(self.added), "stayed": self.stays, "test_paths_changed": self.test_edits(),
                "paths_changed": sum(len(items) for items in self.edits.values()), "documents": self.documents}


class Project:
    """The tracked files of a project, with every module path its code writes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.tracked = [path for path in git(root, "ls-files", "-z").split("\0") if path and (root / path).is_file()]
        self.code = [path for path in self.tracked if is_js(path) or path.endswith(_CODE)]
        self.texts = {path: (root / path).read_bytes().decode("utf-8", "surrogateescape") for path in self.code}
        found = run_helper("module_paths", {"files": [{"path": path, "text": _plain(text)} for path, text in self.texts.items()]})
        self.facts = {item["path"]: item for item in found["files"]}
        self.resolver = SpecifierResolver(root, set(self.tracked))

    def target(self, path: str, written: str) -> str | None:
        """Return the tracked file a module path names."""
        return self.resolver.resolve(path, written)


def _plain(text: str) -> str:
    """Swap bytes that aren't UTF-8 for a mark of the same length, since JSON cannot carry them."""
    return re.sub("[\ud800-\udfff]", "?", text)


def plan_folders(project: Project, found: list[dict[str, Any]]) -> FolderPlan:
    """Work out the moves for every suggested folder, then the paths that must change with them."""
    plan = FolderPlan()
    for item in found:
        _plan_folder(project, item, plan)
    if plan.moves:
        for path in project.code:
            edits = list(_edits(project, plan.moves, path))
            if edits:
                plan.edits[path] = edits
        plan.documents = _documents(project, plan.moves)
    return plan


def _plan_folder(project: Project, found: dict[str, Any], plan: FolderPlan) -> None:
    folder = found["folder"]
    home = {path: group["folder"] for group in found["groups"] for path in group["files"] if not path.endswith(".py")}
    beside = [path for path in project.tracked if posixpath.dirname(path) == folder]
    for path in sorted(beside):
        owner = _tested(path, beside)
        if owner in home:
            home[path] = home[owner]
        elif owner:
            home.pop(path, None)  # a test stays beside its file
    if ROUTED & set(folder.split("/")):
        plan.stays.update(dict.fromkeys(home, "a framework may turn the files of this folder into pages"))
        return
    held = _held(project, folder, home)
    for path in sorted(home):
        owner = _tested(path, beside)
        reason = held.get(path) or next((held[item] for item in [owner, *_tests_of(path, beside)] if item in held), "")
        if reason:
            plan.stays[path] = reason
        else:
            plan.moves[path] = f"{home[path]}/{posixpath.basename(path)}"
    snapshots = f"{folder}/__snapshots__/"
    for path in [item for item in project.tracked if item.startswith(snapshots)]:
        test = f"{folder}/{posixpath.basename(path).removesuffix('.snap')}"
        if test in plan.moves:
            plan.moves[path] = f"{home[test]}/__snapshots__/{posixpath.basename(path)}"


def _tested(path: str, beside: Iterable[str]) -> str:
    """Return the file next to a test that it is named after, such as cart.ts for cart.test.ts, or nothing."""
    if not is_test_path(Path(path)):
        return ""
    name = posixpath.basename(path)
    others = [item for item in beside if item != path and not is_test_path(Path(item))]
    return max((item for item in others if name.startswith(f"{_stem(item)}.")), key=len, default="")


def _tests_of(path: str, beside: list[str]) -> list[str]:
    return [item for item in beside if item != path and _tested(item, beside) == path]


def _stem(path: str) -> str:
    return posixpath.splitext(posixpath.basename(path))[0]


def _held(project: Project, folder: str, home: dict[str, str]) -> dict[str, str]:
    """Say why each file that must stay has to, because something names it that Seams cannot safely rewrite."""
    held: dict[str, str] = {}
    tracked = set(project.tracked)
    for path, new in home.items():
        fact = project.facts.get(path)
        if fact is None or "error" in fact:
            held[path] = "Seams could not read it"
        elif _stem(path) == "index":
            held[path] = "it is the folder's index file"
        elif fact["placed"] or fact["built"]:
            held[path] = "it uses its own place on disk or builds a path while it runs"
        elif f"{new}/{posixpath.basename(path)}" in tracked:
            held[path] = "a file of that name is already there"
    for path, by in _built_elsewhere(project, home).items():
        held.setdefault(path, f"{by} may load it by a path it builds while it runs")
    for path, by in _named_elsewhere(project, folder, home).items():
        held.setdefault(path, f"{by} names it by its path")
    return held


def _built_elsewhere(project: Project, home: dict[str, str]) -> dict[str, str]:
    """Find files another file may load by a path it puts together. The unknown parts could stand for anything."""
    found: dict[str, str] = {}
    names = {path: (path, stem := posixpath.splitext(path)[0], f"{stem}.js") for path in home}
    for by, fact in project.facts.items():
        for pattern in _built_patterns(project, by, fact.get("built", [])):
            hits = (path for path in home if any(map(pattern.fullmatch, names[path])))
            found.update({path: by for path in hits if path not in found})
    return found


def _built_patterns(project: Project, by: str, built: list[str]) -> list[re.Pattern[str]]:
    """Turn the paths one file puts together into patterns, with the parts it only knows when it runs left open."""
    whole = [posixpath.normpath(posixpath.join(posixpath.dirname(by), written)) if written.startswith(".")
             else project.resolver.aliased_path(written) for written in built]
    return [re.compile(".*".join(map(re.escape, path.split("\0")))) for path in whole if path]


def _named_elsewhere(project: Project, folder: str, home: dict[str, str]) -> dict[str, str]:
    """Find files named in configs, scripts, other languages and plain strings, by folder and name as in lib/cart."""
    last = posixpath.basename(folder)
    stems: dict[str, list[str]] = {}
    for path in home:
        stems.setdefault(_stem(path), []).append(path)
    pattern = re.compile(rf"(?<![\w.-]){re.escape(last)}/({'|'.join(map(re.escape, sorted(stems, key=len, reverse=True)))})(?![\w-])")
    named: dict[str, str] = {}
    for path in project.tracked:
        for text in _other_text(project, path):
            for match in pattern.finditer(text):
                named.update({item: path for item in stems[match[1]] if item not in named})
    return named


def _other_text(project: Project, path: str) -> list[str]:
    """Return the text of a file that could name another, leaving out module paths Seams knows how to rewrite."""
    if path in project.facts:
        fact = project.facts[path]
        # A path to a file git doesn't track, such as a compiled copy in dist, still depends on where the original is.
        unknown = [item["text"] for item in fact.get("paths", []) if project.target(path, item["text"]) is None]
        return [*fact.get("strings", []), *unknown] if "error" not in fact else [project.texts[path]]
    return [read_other(project.root, path)]


def _documents(project: Project | PythonProject, moves: dict[str, str]) -> list[str]:
    """List the documents that still give an old path, which a person should look at."""
    pages = {path: read_text(project.root / path) for path in project.tracked if path.endswith(WORDS)}
    return [page for page, text in pages.items() if any(path in text for path in moves)]


def _edits(project: Project, moves: dict[str, str], path: str) -> Iterable[dict[str, Any]]:
    for item in project.facts[path].get("paths", []):
        new = _new_path(project, moves, path, item["text"])
        if new != item["text"]:
            yield {**item, "new": new}


def _new_path(project: Project, moves: dict[str, str], path: str, written: str) -> str:
    """Write a module path as it must be after the moves, in the style it was written in."""
    target = project.target(path, written)
    moved = moves.get(target or "")
    if not written.startswith("."):
        if not moved:
            return written
        return _aliased(written, str(target), moved)
    if not moved and path not in moves:
        return written
    base = posixpath.normpath(posixpath.join(posixpath.dirname(path), written))
    if moved:
        base = posixpath.join(posixpath.dirname(moved), posixpath.basename(base))
    new = posixpath.relpath(base, posixpath.dirname(moves.get(path, path)) or ".")
    new = new if new.startswith(".") else f"./{new}"
    return f"{new}/" if written.endswith("/") else new


def _aliased(written: str, target: str, moved: str) -> str:
    """Write an aliased path such as @/lib/cart for the file's new place, keeping the alias it was written with."""
    parts, old = written.split("/"), posixpath.splitext(target)[0].split("/")
    last = posixpath.splitext(parts[-1])[0] if posixpath.splitext(parts[-1])[0] == old[-1] else parts[-1]
    names, same = [*parts[:-1], last], 0
    while same < min(len(names), len(old)) and names[-1 - same] == old[-1 - same]:
        same += 1
    alias, folder = parts[:len(parts) - same], "/".join(old[:len(old) - same])
    if not same or (folder and not moved.startswith(f"{folder}/")):
        return written
    inside = posixpath.dirname(moved)[len(folder):].strip("/")
    return "/".join([*alias, *([inside] if inside else []), parts[-1]])


def rewritten(text: str, edits: list[dict[str, Any]], key: str = "new") -> str:
    """Put the new paths in. Places count UTF-16 units, as JavaScript does."""
    data = text.encode("utf-16-le", "surrogatepass")
    for item in sorted(edits, key=lambda item: -item["start"]):
        data = data[:item["start"] * 2] + item[key].encode("utf-16-le") + data[item["end"] * 2:]
    return data.decode("utf-16-le", "surrogatepass")


def move_folders(root: Path, found: list[dict[str, Any]], config: ProofSettings) -> tuple[ApplyReport | None, FolderPlan]:
    """Move the files on a new branch in a scratch copy, prove it there, then switch to it. Nothing to move means no branch."""
    script, python, plan = plan_all(root, found)
    if not plan.moves:
        return None, plan
    start = git(root, "rev-parse", "HEAD").strip()
    names = ", ".join(item["folder"] for item in found)
    done = apply_moves(root, [], config, skip=_SKIP_STEPS, link=True,
                       change=lambda work, branch, report: _change(work, branch, report, (script, python), plan, names),
                       extra=(("only paths changed", lambda work: _only_paths(work, start, script, plan, python)),))
    return done, plan


def plan_all(root: Path, found: list[dict[str, Any]]) -> tuple[Project | None, PythonProject | None, FolderPlan]:
    """Plan the moves of both languages as one. Node only starts when a file to move is JS or TS."""
    files = [path for item in found for group in item["groups"] for path in group["files"]]
    script = Project(root) if any(is_js(path) or path.endswith(_CODE) for path in files) else None
    python = PythonProject(root) if any(path.endswith(".py") for path in files) else None
    plan = plan_folders(script, found) if script else FolderPlan()
    if script:
        plan.added.update(_index_files(script, found, plan.moves))
    if python:
        wanted = {path: (group["folder"], group.get("purpose", "")) for item in found for group in item["groups"] for path in group["files"]}
        plan_python(python, wanted, plan)
        plan.documents = sorted({*plan.documents, *_documents(python, plan.moves)})
    return script, python, plan


def _index_files(project: Project, found: list[dict[str, Any]], moves: dict[str, str]) -> dict[str, str]:
    """Write the index file a JS or TS folder needs to be a package. It passes on what the rest of the project uses."""
    added = {}
    now = {moves.get(path, path): path for path in project.code}
    for folder in sorted({group["folder"] for item in found for group in item["groups"] if group.get("package")}):
        inside = {old for new, old in now.items() if new.startswith(f"{folder}/") and not is_test_path(Path(old))}
        if not inside or any(_stem(new) == "index" and posixpath.dirname(new) == folder for new in now):
            continue
        written = [(target, item["text"]) for path in project.code if path not in inside
                   for item in project.facts[path].get("paths", []) if (target := project.target(path, item["text"])) in inside]
        lines = []
        for path in sorted({target for target, _ in written}):
            new = moves.get(path, path)
            ending = next((posixpath.splitext(text)[1] for _, text in written if posixpath.splitext(text)[1] in _ENDINGS), "")
            lines.append(f'export * from "./{posixpath.splitext(new[len(folder) + 1:])[0]}{ending}";')
        script = any(path.endswith((".ts", ".tsx", ".mts", ".cts")) for path in inside)
        added[f"{folder}/index.{'ts' if script else 'js'}"] = "\n".join(lines) + "\n"
    return added


def _change(work: Path, branch: str, report: ApplyReport, projects: tuple[Project | None, PythonProject | None], plan: FolderPlan,
            names: str) -> None:
    script, python = projects
    for path in sorted({*plan.moves, *plan.edits}):
        new = work / plan.moves.get(path, path)
        if script and path in script.texts:
            data = rewritten(script.texts[path], plan.edits.get(path, [])).encode("utf-8", "surrogateescape")
        elif python and path in python.texts:
            data = python.write(path, plan.edits.get(path, []))
        else:
            data = (work / path).read_bytes()
        mode = (work / path).stat().st_mode
        if path in plan.moves:
            (work / path).unlink()
        new.parent.mkdir(parents=True, exist_ok=True)
        new.write_bytes(data)
        os.chmod(new, mode)
    for path, text in plan.added.items():
        (work / path).write_text(text, encoding="utf-8")
    git(work, "add", "-A", "--", *sorted({*plan.moves, *plan.moves.values(), *plan.edits, *plan.added}))
    git_commit(work, report, "-m", f"Sort {names} into subfolders\n\n{len(plan.moves)} files moved. Only the paths in imports and "
               f"mocks changed.\n\n{TRAILER}: {branch}\n")


def _only_paths(work: Path, start: str, project: Project | None, plan: FolderPlan, python: PythonProject | None = None) -> Check:
    """Read the result afresh. Every module path must lead where it did, and all other text must be the same."""
    name = "only paths changed"
    expected = {*plan.moves, *plan.moves.values(), *plan.edits, *plan.added}
    changed = {path for path in git(work, "diff", "--name-only", "--no-renames", "-z", start, "HEAD").split("\0") if path}
    problems = [f"{path} changed and should not have" for path in sorted(changed - expected)]
    if project:
        after = Project(work)
        for path in project.code:
            problems += _differences(project, after, plan.moves, path)
    if python:
        now = PythonProject(work)
        for path in python.trees:
            problems += python_differences(python, now, plan.moves, path)
    if problems:
        return Check(name, "fail", f"{len(problems)} problems. {'. '.join(problems[:5])}.", problems)
    count = sum(len(items) for items in plan.edits.values())
    return Check(name, "pass", f"{len(plan.moves)} files moved and {count} paths updated. Every import still leads to the same file, "
                               "and nothing else in any file changed.")


def _differences(before: Project, after: Project, moves: dict[str, str], path: str) -> list[str]:
    new = moves.get(path, path)
    if new not in after.facts:
        return [f"{new} is missing"]
    old_paths, new_paths = before.facts[path].get("paths", []), after.facts[new].get("paths", [])
    blank = [rewritten(text, [{**item, "new": ""} for item in items])
             for text, items in ((before.texts[path], old_paths), (after.texts[new], new_paths))]
    if blank[0] != blank[1] or len(old_paths) != len(new_paths):
        return [f"{new} changed in more than its paths"]
    problems = []
    for old, now in zip(old_paths, new_paths):
        target = before.target(path, old["text"])
        if after.target(new, now["text"]) != (moves.get(target, target) if target else None):
            problems.append(f"{new} no longer finds {old['text']}")
    return problems


def show_moved(root: Path, done: ApplyReport | None, plan: FolderPlan) -> list[str]:
    """Say what moved, what stayed and why, and call out every path changed inside a test."""
    lines = []
    if plan.stays:
        lines += ["LEFT WHERE THEY ARE", *(f"  {path}, because {why}" for path, why in sorted(plan.stays.items())), ""]
    if done is None:
        return [*lines, "No file could be moved safely, so nothing was changed."]
    tests = plan.test_edits()
    if tests:
        files = len({item["file"] for item in tests})
        lines += [f"CHANGED IN TESTS, {len(tests)} path{'s' * (len(tests) != 1)} in {files} file{'s' * (files != 1)} and nothing else"]
        lines += [f"  {item['file']}  {item['from']} is now {item['to']}{' (a mock)' if item['kind'] == 'mock' else ' (a name in a string)' if item['kind'] == 'string' else ''}" for item in tests]
        lines.append("")
    if plan.documents:
        lines += [f"These documents still give an old path. {', '.join(plan.documents[:10])}.", ""]
    if any(path.endswith(".py") and not is_test_path(Path(path)) for path in plan.moves):
        lines += [("Code outside this project that imports these Python files by their old path has to change too. Names a package's "
                  "__init__.py passes on still work."), ""]
    proof = [f"  {line.strip()}" for line in done.proof.lines()] if done.proof else []
    return [*lines, "RESULT", f"  {len(plan.moves)} files moved, on branch {done.branch}.", *proof,
            f"  git switch {done.start_branch} goes back, and seams undo on this branch takes it out."]
