"""Run seams folders: suggest subfolders for a folder that holds too many files to look through, and move them when asked.

Small files are left as files. In the tests behind this, joining them made code harder to find on every project, while
subfolders by job helped a reader who opens one folder at a time and made no clear difference to one who sees every
file at once, as an AI tool does.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from codeseams.model_rules import forecast
from codeseams.running.asks import folder_ask
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.js_files.js_paths import SpecifierResolver
from codeseams.model_rules.model_groups import CallGroups
from codeseams.models import ModelError, ask_json
from codeseams.proving.proof import python_files
from codeseams.proving.proof_cycles import import_graph
from codeseams.proving.proof_js import read_facts
from codeseams.scoring.score_sources import ScoreError, SourceFile, source_files
from codeseams.source_files import is_js, is_test_path

CROWDED = 40  # files directly in one folder, more than fit on a screen
NEARLY = 3  # this many outside files or fewer and a group is close to standing alone
PACKAGES = ":packages"
EDIT_HINT = "To change a name or a file's place, save this with --json, edit it and give it back with --use FILE."
PURPOSE_LENGTH = 140
ANSWER_TOKENS = 12_000
VAGUE = ("utils", "helpers", "common", "misc", "core", "shared", "other")
NO_MODEL = "seams folders needs a model to group files by job. Set one in [tool.seams.model], or start Ollama or LM Studio."


def crowded_folders(files: list[str]) -> list[tuple[str, int]]:
    """Return each folder with too many files directly in it, the fullest first."""
    counts = Counter(Path(path).parent.as_posix() for path in files)
    return sorted(((folder, count) for folder, count in counts.items() if count >= CROWDED), key=lambda item: (-item[1], item[0]))


def run_folders(root: Path, folder: str, settings: Any, groups: Callable[[], CallGroups | None], as_json: bool,
                stdout: TextIO, stderr: TextIO, move: bool = False, tests: str | None = None, given: str | None = None) -> ExitCode:
    """Suggest subfolders for one folder, or for every crowded folder when none is named, and move the files on *move*.

    *given* is a file with folders to use as they are, or PACKAGES for those that could be packages. Neither asks a model.
    """
    if move and not forecast.only() and (code := _not_ready(root, stderr)):
        return code
    if given:
        return _run_given(root, folder, settings, as_json, stdout, stderr, move, tests, given)
    try:
        files = source_files(root, warn=lambda message: print(message, file=stderr))
        chosen = [Path(folder).as_posix()] if folder else [name for name, _ in crowded_folders([file.path for file in files])]
        inside = {name: [file for file in files if Path(file.path).parent.as_posix() == name] for name in chosen}
        if folder and not inside[chosen[0]]:
            print(f"There are no code files directly in {folder}.", file=stderr)
            return ExitCode.TOOL_ERROR
        if not chosen:
            print(json.dumps({"folders": []}) if as_json else f"No folder holds {CROWDED} or more code files, so there is nothing to sort.",
                  file=stdout)
            return ExitCode.CLEAN
        models = groups()
        if models is None or not models.has("plan"):
            print(NO_MODEL, file=stderr)
            return ExitCode.TOOL_ERROR
        uses = project_imports(root)
        forecast.before([folder_ask(_question(name, inside[name], _numbers(inside[name]), uses), len(inside[name]))
                         for name in chosen], models)
        found = [_folder(name, inside[name], uses, models.model("plan")) for name in chosen]
    except (HelperError, ScoreError, ModelError, OSError) as error:
        print(f"{error}", file=stderr)
        return ExitCode.TOOL_ERROR
    return _finish(root, found, (as_json, move, tests), settings, stdout, stderr, models)


def _finish(root: Path, found: list[dict[str, Any]], options: tuple[bool, bool, str | None], settings: Any, stdout: TextIO, stderr: TextIO,
            models: CallGroups | None = None) -> ExitCode:
    """Show the folders and, when asked, move the files."""
    as_json, move, tests = options
    if not as_json:
        print("\n".join(line for item in found for line in _show(item)), file=stdout, flush=True)
    code, result, said = ExitCode.CLEAN, {}, ["Nothing was moved. Add --move to do it on a new branch.", EDIT_HINT]
    if move:
        code, result, said = _move(root, found, settings, tests, stderr)
    if as_json:
        print(json.dumps({"folders": found, **result, **(models.as_json() if models else {})}, indent=2), file=stdout)
    else:
        print("\n".join([*said, *(models.lines() if models else [])]), file=stdout)
    return code


def _run_given(root: Path, folder: str, settings: Any, as_json: bool, stdout: TextIO, stderr: TextIO, move: bool,
               tests: str | None, given: str) -> ExitCode:
    """Show or make folders nobody has to be asked about, those of a file or those that could be packages."""
    from codeseams.packaging.package_groups import all_groups, as_folders
    from codeseams.packaging.package_index import build_index
    from codeseams.packaging.package_js import find_js_packages

    try:
        if given == PACKAGES:
            scan = find_js_packages(root, settings, lambda message: print(message, file=stderr))
            found = as_folders(all_groups(build_index(root, settings), scan))
        else:
            found = read_folders(root, given)
    except (FoldersFileError, HelperError, OSError) as error:
        print(f"{error}", file=stderr)
        return ExitCode.TOOL_ERROR
    found = [item for item in found if not folder or item["folder"] == Path(folder).as_posix()]
    uses = project_imports(root) if found else {}
    for item in found:
        item["groups"] = [{**_group("", {**group, "folder": group["folder"]}, set(group["files"]), uses), "package": group.get("package", False)}
                          for group in item["groups"]]
    if not found:
        print(json.dumps({"folders": []}) if as_json else "Nothing has to move.", file=stdout)
        return ExitCode.CLEAN
    return _finish(root, found, (as_json, move, tests), settings, stdout, stderr)


class FoldersFileError(Exception):
    """The file given with --use does not say which files go where."""


def read_folders(root: Path, given: str) -> list[dict[str, Any]]:
    """Read folders a person wrote or edited, in the shape --json prints. Every file must be there and go to one place."""
    try:
        listed = json.loads((root / given).read_text(encoding="utf-8"))["folders"]
        found = [{"folder": str(item["folder"]), "files": 0, "stay": [], "groups": [
            {"folder": Path(group["folder"]).as_posix(), "purpose": str(group.get("purpose", "")), "files": [str(path) for path in group["files"]],
             "package": bool(group.get("package", False))} for group in item["groups"]]} for item in listed]
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
        raise FoldersFileError(f"{given} is not a folders file ({type(error).__name__}: {error}). seams folders --json shows the shape. "
                               "Nothing was changed.") from error
    files = [path for item in found for group in item["groups"] for path in group["files"]]
    twice = next((path for path, count in Counter(files).items() if count > 1), None)
    gone = next((path for path in files if not (root / path).is_file()), None)
    if twice or gone:
        raise FoldersFileError(f"{given} names {twice or gone}, which {'goes to two folders' if twice else 'is not there'}. Nothing was changed.")
    outside = next((group["folder"] for item in found for group in item["groups"] if group["folder"].startswith(("/", ".."))), None)
    if outside:
        raise FoldersFileError(f"{given} would put files in {outside}, which is outside the project. Nothing was changed.")
    for item in found:
        item["files"] = sum(len(group["files"]) for group in item["groups"])
    return found


def _not_ready(root: Path, stderr: TextIO) -> ExitCode | None:
    """Refuse a move from a folder with uncommitted changes before any model is asked."""
    from codeseams.applying.apply import ApplyRefused, check_start

    try:
        check_start(root, root / "seams.plan.toml")
    except ApplyRefused as error:
        print(str(error).replace("seams apply", "seams folders"), file=stderr)
        return ExitCode(error.code)
    return None


def _move(root: Path, found: list[dict[str, Any]], settings: Any, tests: str | None,
          stderr: TextIO) -> tuple[ExitCode, dict[str, Any], list[str]]:
    """Move the files into the suggested folders, with the project's own tests as proof."""
    from codeseams.applying.apply import ApplyFailed, ApplyRefused
    from codeseams.folder_sorting.folder_move import move_folders, show_moved
    from codeseams.proving.proof import ProofConfigError, proof_settings
    from codeseams.split_run.repo import with_guess, with_tests

    try:
        config = proof_settings(with_guess(with_tests(settings, tests), root, _mostly_js(found)))
        done, plan = move_folders(root, found, config)
    except (ApplyFailed, ApplyRefused) as error:
        print(f"{error}", file=stderr)
        kept, proof = getattr(error, "failed_branch", ""), getattr(error, "proof", None)
        if kept:
            print(f"The attempt is kept on branch {kept} for a look.", file=stderr)
        if proof is not None:
            print("\n".join(proof.lines()), file=stderr)
        return ExitCode(error.code), {"moved": None}, []
    except (ProofConfigError, HelperError) as error:
        print(f"{str(error).rstrip('.')}. Nothing was changed.", file=stderr)
        return ExitCode.TOOL_ERROR, {"moved": None}, []
    return ExitCode.CLEAN, {**plan.as_json(), **(done.as_json() if done else {})}, show_moved(root, done, plan)


def _mostly_js(found: list[dict[str, Any]]) -> bool:
    """Say which language's tests to look for when nobody named the command."""
    files = [path for item in found for group in item["groups"] for path in group["files"]]
    return sum(map(is_js, files)) * 2 > len(files)


def project_imports(root: Path) -> dict[str, set[str]]:
    """Map each code file git tracks to the project files it imports, types and tests included."""
    uses = {path: set(targets) for path, targets in import_graph(root, python_files(root)).items()}
    facts = read_facts(root, {}) if any(is_js(path) for path in _tracked_names(root)) else None
    if facts:
        resolver = SpecifierResolver(root, facts.files)
        for path, item in facts.files.items():
            named = {entry["from"] for entry in item.get("imports", [])} | set(item.get("runtime", []))
            uses[path] = {target for name in named if (target := resolver.resolve(path, name))} - {path}
    return uses


def _tracked_names(root: Path) -> list[str]:
    from codeseams.applying.apply import git

    return git(root, "ls-files", "-z").split("\0")


def _numbers(files: list[SourceFile]) -> dict[str, int]:
    return {file.path: number for number, file in enumerate(files, 1)}


def _folder(name: str, files: list[SourceFile], uses: dict[str, set[str]], model: Any) -> dict[str, Any]:
    numbers = _numbers(files)
    answer = ask_json(model, [{"role": "user", "content": _question(name, files, numbers, uses)}], schema={"type": "object"},
                      max_tokens=ANSWER_TOKENS, check=lambda value: _problem(value, len(files)))
    paths = {number: path for path, number in numbers.items()}
    made = [_group(name, item, {paths[number] for number in item["files"]}, uses) for item in answer["groups"]]
    placed = {path for item in made for path in item["files"]}
    return {"folder": name, "files": len(files), "groups": sorted(made, key=lambda item: item["folder"]),
            "stay": sorted(set(numbers) - placed)}


def _question(name: str, files: list[SourceFile], numbers: dict[str, int], uses: dict[str, set[str]]) -> str:
    rows = []
    for file in files:
        inside = ",".join(str(numbers[path]) for path in sorted(uses.get(file.path, ())) if path in numbers)
        rows.append(f"{numbers[file.path]} {Path(file.path).name} # {file.purpose[:PURPOSE_LENGTH]} | uses {inside or '-'}")
    return ("One folder of a project has too many files to find anything in. Group them into subfolders by the job they do, so a "
            "newcomer can guess the subfolder from a plain question. Prefer groups that lean on each other and little on the rest, "
            "so a group could be reused. 4 to 25 files a group. Files that fit nowhere may be left out and stay where they are. "
            f"Never use vague names such as {', '.join(VAGUE)}. Return only JSON "
            '{"groups":[{"folder":"short-name","purpose":"one plain sentence","files":[1,2]}]}.\n'
            f"FOLDER {name}\n" + "\n".join(rows))


def _problem(value: dict[str, Any], count: int) -> str | None:
    """Say what is wrong with the model's groups, or None. Every file goes in one group at most."""
    groups = value.get("groups")
    if not isinstance(groups, list) or not groups:
        return "Return a groups list."
    seen: set[int] = set()
    return next((problem for item in groups if (problem := _group_problem(item, count, seen))), None)


def _group_problem(item: Any, count: int, seen: set[int]) -> str | None:
    """Check one group and add its files to *seen*."""
    if not isinstance(item, dict) or not isinstance(item.get("folder"), str) or not isinstance(item.get("files"), list):
        return "Every group needs a folder name and a files list."
    if "/" in item["folder"] or item["folder"].lower() in ("", ".", "..", *VAGUE):
        return f"{item['folder']!r} is not a clear folder name."
    for number in item["files"]:
        if not isinstance(number, int) or not 1 <= number <= count:
            return f"There is no file {number}."
        if number in seen:
            return f"File {number} is in two groups."
        seen.add(number)
    return None


def _group(folder: str, item: dict[str, Any], files: set[str], uses: dict[str, set[str]]) -> dict[str, Any]:
    """Say what a group leans on outside itself and who uses it, which decides whether it could be reused."""
    needs = {target for path in files for target in uses.get(path, ()) if target not in files}
    users = {path for path, targets in uses.items() if path not in files and targets & files and not is_test_path(Path(path))}
    place = "" if folder in ("", ".") else f"{folder}/"
    return {"folder": f"{place}{item['folder']}", "purpose": str(item.get("purpose", "")), "files": sorted(files),
            "needs": sorted(needs), "used_by": len(users)}


def _show(found: dict[str, Any]) -> list[str]:
    lines = [_title(found), ""]
    for item in found["groups"]:
        lines += [f"  {item['folder']}, {len(item['files'])} files", *([f"      {item['purpose']}"] if item["purpose"] else []), f"      {_reuse(item)}"]
    if found["stay"]:
        lines.append(f"  {len(found['stay'])} would stay where they are.")
    return [*lines, ""]


def _title(found: dict[str, Any]) -> str:
    count, files = len(found["groups"]), found["files"]
    if "stay" in found and not found["stay"] and any("package" in item for item in found["groups"]):
        return f"{files} file{'s' * (files != 1)} would move out of {found['folder']}."
    return f"{found['folder']} holds {files} files. {count} subfolder{'s' * (count != 1)} would sort them."


def _reuse(item: dict[str, Any]) -> str:
    needs, users = item["needs"], item["used_by"]
    by = f"{users or 'no'} other file{'s use' if users > 1 else ' uses'} it"
    if not needs and users:
        return f"Could stand alone today. It needs nothing else here, and {by}."
    if not needs:
        return "It imports nothing else here, but nothing imports it either, so it may be joined up some other way."
    if len(needs) <= NEARLY:
        return f"Close to standing alone. It still needs {', '.join(needs)}, and {by}."
    return f"Needs {len(needs)} other files here, and {by}."
