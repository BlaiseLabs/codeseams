"""Run seams explain: say what a codebase is for, which parts it has, where to start reading and what could be a package.

Everything is read from the code. With a model set, each part also gets a plain sentence or two, kept under model_written so a
reader can tell what was measured and what was put into words.
"""

from __future__ import annotations

import ast
import json
import posixpath
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from codeseams import __version__
from codeseams.applying.apply import ApplyRefused, git
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError
from codeseams.model_rules import forecast
from codeseams.model_rules.forecast import Ask
from codeseams.model_rules.model_groups import CallGroups
from codeseams.models import ModelError, ask_json
from codeseams.package_map.package_text import comment_use, written_use
from codeseams.package_map.workspace_toml import WorkspaceError, read
from codeseams.packaging.package_groups import LOOSE, Group, _first_word, all_groups, language_code
from codeseams.packaging.package_js import find_js_packages, head_file
from codeseams.packaging.packages import Unit, find_packages

VERSION = 6
SHOWN_FILES, SHOWN_PARTS, SHOWN_STEPS = 6, 30, 8
PROMPT_LIMIT = 9_000
ANSWER_TOKENS, PART_TOKENS = 4_000, 90
DESCENDS = 0.6  # a folder with this much of the code is the project's main folder, and the parts are inside it
_MARKUP = re.compile(r"^(#|!\[|\[!|<|>|---|===|```|\||[-*] )")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


@dataclass
class Read:
    """What was read from the code, before it is put into parts."""

    lines: dict[str, int] = field(default_factory=dict)
    says: dict[str, str] = field(default_factory=dict)
    uses: dict[str, set[str]] = field(default_factory=dict)
    starts: set[str] = field(default_factory=set)
    homes: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    ready: list[dict[str, Any]] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)


def run_explain(root: Path, part: str, settings: Any, groups: Callable[[], CallGroups | None], options: dict[str, Any],
                stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Explain the codebase, or one part of it, and save it as JSON when asked."""
    try:
        found = explain(root, settings, lambda message: print(message, file=stderr))
        if not found["parts"]:
            print("There is no Python, JavaScript or TypeScript code here to explain.", file=stderr)
            return ExitCode.TOOL_ERROR
        models = None if options.get("facts") else groups()
        if models is not None and models.has("plan"):
            _put_into_words(found, models)
    except (HelperError, ModelError, OSError) as error:
        print(f"{error}", file=stderr)
        return ExitCode.TOOL_ERROR
    chosen = [item for item in found["parts"] if part and part.strip("/") in (item["name"], item["folder"])]
    if part and not chosen:
        print(f"There is no part called {part}. The parts are {', '.join(item['name'] for item in found['parts'])}.", file=stderr)
        return ExitCode.PROBLEMS_FOUND
    saved = _save(root, found, options.get("save")) if options.get("save") is not None else ""
    if options.get("as_json"):
        print(json.dumps(chosen[0] if chosen else found, indent=2, ensure_ascii=False), file=stdout)
        return ExitCode.CLEAN
    lines = _show_part(chosen[0]) if chosen else _show(found)
    print("\n".join([*lines, *([f"Saved in {saved}."] if saved else []), *(models.lines() if models is not None else [])]), file=stdout)
    return ExitCode.CLEAN


def _save(root: Path, found: dict[str, Any], given: str) -> str:
    """Write the JSON where asked, by default beside the documents."""
    path = root / (given or ("docs/explain.json" if (root / "docs").is_dir() else "explain.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def explain(root: Path, settings: Any, warn: Callable[[str], None]) -> dict[str, Any]:
    """Return everything that can be said without a model."""
    data, manifest = _toml(root / "pyproject.toml"), _json(root / "package.json")
    found = _read(root, settings, warn)
    main = _main_folder({path: count for path, count in found.lines.items() if not _home(path, found)})
    part_of = _parts(found, main)
    parts = _describe(found, part_of, main)
    groups = found.groups
    crowded = Counter(posixpath.dirname(path) or "." for path in found.lines)
    largest = max(found.lines, key=lambda path: found.lines[path], default="")
    project = data.get("project", {})
    name = str(project.get("name") or manifest.get("name") or root.name)
    return {
        "about": f"What {name} is made of, read from its code by seams explain. Anything under model_written was put into words by a model.",
        "version": VERSION, "seams": __version__, "commit": _commit(root), "name": name,
        "purpose": {"description": str(project.get("description") or manifest.get("description") or ""), "readme": _first_paragraph(root)},
        "size": {"files": len(found.lines), "lines": sum(found.lines.values()), "main_folder": main or ".",
                 "largest_file": {"file": largest, "lines": found.lines.get(largest, 0)},
                 "fullest_folder": dict(zip(("folder", "files"), crowded.most_common(1)[0])) if crowded else {}, "left_out": "tests"},
        "ways_in": _ways_in(root, data, manifest, found, part_of),
        "parts": parts,
        "packages": {"inside": [{"name": name, "folder": folder} for folder, name in found.homes.items()],
                     "ready": found.ready, "once_their_files_sit_together": [item.as_json() for item in groups if item.moves]},
        "skipped": found.skipped,
    }


def _commit(root: Path) -> str:
    try:
        return git(root, "rev-parse", "--short", "HEAD").strip()
    except ApplyRefused:
        return ""


def _read(root: Path, settings: Any, warn: Callable[[str], None]) -> Read:
    """Read both languages. Node only starts when there are JS or TS files."""
    index, candidates, _ = find_packages(root, settings)
    scan = find_js_packages(root, settings, warn)
    found = Read(homes=dict(index.homes), skipped=sorted([*index.skipped, *scan.skipped]), groups=all_groups(index, scan))
    for code in (language_code(index), language_code(scan)):
        found.lines.update(code.lines)
        found.uses.update(code.uses)
    own = [path for path in found.lines if path in index.trees]
    found.starts = {path for path in own if path.endswith("__main__.py") or _has_main(index.trees[path])}
    found.says = {path: comment_use(scan.files[path]["comments"]) or "" for path in found.lines if path not in index.trees}
    found.says.update({path: written_use(index.texts[path], index.trees[path]) or "" for path in own})
    for item in [*candidates, *scan.candidates]:
        head = _head(item.unit)
        found.ready.append({"name": item.unit.name, "language": item.unit.language, "lines": item.lines, "says": found.says.get(head, ""),
                            "public_names": sorted(item.names), "third_party": sorted(item.third_party), "used_by": sorted(item.callers)})
    return found


def _head(unit: Unit) -> str:
    """Return the file whose first line says what a folder or file is for."""
    if unit.language != "python":
        return head_file(unit)
    return f"{unit.name}/__init__.py" if unit.directory else unit.name


def _has_main(tree: ast.Module) -> bool:
    return any(isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and isinstance(node.test.left, ast.Name)
               and node.test.left.id == "__name__" for node in tree.body)


def _main_folder(lines: dict[str, int]) -> str:
    """Go down from the top while one folder holds most of the code."""
    folder, total = "", sum(lines.values())
    while True:
        inside: Counter[str] = Counter()
        for path, count in lines.items():
            head, _, rest = path[len(folder) + 1 if folder else 0:].partition("/")
            if rest and (not folder or path.startswith(f"{folder}/")):
                inside[head] += count
        best = inside.most_common(1)
        if not best or best[0][1] < DESCENDS * total:
            return folder
        folder = posixpath.join(folder, best[0][0])


def _parts(found: Read, main: str) -> dict[str, tuple[str, str]]:
    """Give each file its part, as a name and the folder it is in.

    A part is a package inside the project, a folder of the main folder, or loose files that start with the same word.
    """
    loose = [path for path in found.lines if posixpath.dirname(path) == main]
    placed = {path: _part(path, found, main) for path in found.lines}
    if len(loose) < LOOSE:
        return placed
    words = Counter(_first_word(path) for path in loose)
    folders = {_first_word(name): (name, folder) for name, folder in placed.values() if folder != main and posixpath.dirname(folder) == main}
    for path in loose:
        word = _first_word(path)
        placed[path] = folders.get(word) or ((word, main) if words[word] >= 3 else placed[path])
    return placed


def _home(path: str, found: Read) -> str:
    """Return the folder of the package inside the project that holds a file, or nothing."""
    return next((folder for folder in found.homes if path.startswith(f"{folder}/")), "")


def _part(path: str, found: Read, main: str) -> tuple[str, str]:
    """Return the package or folder a file is in, as a name and a path."""
    home = _home(path, found)
    if home:
        return found.homes[home], home
    above = main if not main or path.startswith(f"{main}/") else ""
    head, _, rest = path[len(above) + 1 if above else 0:].partition("/")
    return (head, posixpath.join(above, head)) if rest else (posixpath.basename(main) or "top", main or ".")


def _describe(found: Read, part_of: dict[str, tuple[str, str]], main: str) -> list[dict[str, Any]]:
    """Describe each part, the one the rest of the code leans on most first."""
    users: dict[str, set[str]] = {path: set() for path in found.lines}
    for path, used in found.uses.items():
        for item in used:
            users[item].add(path)
    parts = []
    for part in sorted(set(part_of.values())):
        files = [path for path in found.lines if part_of[path] == part]
        needs = Counter(part_of[item][0] for path in files for item in found.uses[path] if part_of[item] != part)
        by = Counter(part_of[item][0] for path in files for item in users[path] if part_of[item] != part)
        outside = {path: sum(1 for item in users[path] if part_of[item] != part) for path in files}
        first = max(files, key=lambda path: (outside[path], path in found.starts, not users[path] and len(found.uses[path]), found.lines[path]))
        openers = [path for path in files if posixpath.basename(path).partition(".")[0] in ("__init__", "index") and found.says[path]]
        opener = min(openers, key=lambda path: (path.count("/"), path), default="") if part[1] != main else ""
        parts.append({"name": part[0], "folder": part[1], "says": found.says.get(opener, ""), "files_count": len(files), "lines": sum(found.lines[path] for path in files),
                      "start_here": first, "start_here_why": _why(outside[first], first in found.starts, len(files)),
                      "uses": dict(needs.most_common()), "used_by": dict(by.most_common()),
                      "files": [{"file": path, "lines": found.lines[path], "says": found.says[path], "imported_by": len(users[path])}
                                for path in sorted(files, key=lambda path: -found.lines[path])]})
    return sorted(parts, key=lambda item: (-sum(item["used_by"].values()), item["name"]))


def _why(outside: int, starts: bool, files: int) -> str:
    if outside:
        return f"{outside} file{'s' * (outside != 1)} in other parts use{'s' * (outside == 1)} it"
    if files == 1:
        return "it is the only file"
    return "the program starts here" if starts else "nothing imports it and it brings in the rest"


def _ways_in(root: Path, data: dict[str, Any], manifest: dict[str, Any], found: Read, part_of: dict[str, tuple[str, str]]) -> list[dict[str, Any]]:
    """List what people run or import first, with the parts each goes through."""
    names: dict[str, str] = {}
    project = data.get("project", {})
    for name, place in {**project.get("scripts", {}), **project.get("gui-scripts", {})}.items():
        module = str(place).partition(":")[0].replace(".", "/")
        path = next((path for path in found.lines if path.removesuffix(".py").endswith(module) or path.endswith(f"{module}/__init__.py")), "")
        if path:
            names.setdefault(path, f"the command {name}")
    programs = manifest.get("bin", {})
    for name, place in (programs if isinstance(programs, dict) else {str(manifest.get("name")): programs}).items():
        path = posixpath.normpath(str(place))
        if path in found.lines:
            names.setdefault(path, f"the command {name}")
    for key in ("module", "main"):
        path = posixpath.normpath(str(manifest.get(key, "")))
        if path in found.lines:
            names.setdefault(path, "what other code imports")
    for path in sorted(found.starts):
        names.setdefault(path, "a file people run")
    return [{"what": what, "file": path, "parts_in_order": _walk(path, found, part_of)} for path, what in names.items()]


def _walk(start: str, found: Read, part_of: dict[str, tuple[str, str]]) -> list[str]:
    """Return the parts reached from a file, nearest first."""
    seen, line, parts = {start}, [start], [part_of[start][0]]
    while line:
        path = line.pop(0)
        for item in sorted(found.uses[path] - seen, key=lambda item: -found.lines[item]):
            seen.add(item)
            line.append(item)
            if part_of[item][0] not in parts:
                parts.append(part_of[item][0])
    return parts


def _first_paragraph(root: Path) -> str:
    """Return the first plain paragraph of the README."""
    path = next((path for name in ("README.md", "readme.md", "README.rst", "README") if (path := root / name).is_file()), None)
    if path is None:
        return ""
    for block in re.split(r"\n\s*\n", re.sub(r"<!--.*?-->|```.*?```", "", path.read_text(encoding="utf-8", errors="replace"), flags=re.DOTALL)):
        line = " ".join(block.split())
        if line and not _MARKUP.match(line) and len(line) > 30:
            return _LINK.sub(r"\1", line)[:500]
    return ""


def _toml(path: Path) -> dict[str, Any]:
    try:
        return read(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, WorkspaceError):
        return {}


def _json(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _put_into_words(found: dict[str, Any], models: CallGroups) -> None:
    """Ask the model for a plain sentence or two on each part, from the files' own first lines. No code is sent."""
    batches = _batches(found)
    prompts = [_question(found, batch, number == 0) for number, batch in enumerate(batches)]
    forecast.before([Ask(len(prompt), 80 + PART_TOKENS * len(batch)) for prompt, batch in zip(prompts, batches)], models)
    for number, (prompt, batch) in enumerate(zip(prompts, batches)):
        check = _Check([item["name"] for item in batch], number == 0)
        ask_json(models.model("plan"), [{"role": "user", "content": prompt}], schema={"type": "object"}, max_tokens=ANSWER_TOKENS, check=check)
        if number == 0:
            found["purpose"]["model_written"] = check.overall
        for item in batch:
            if item["name"] in check.words:
                item["model_written"] = check.words[item["name"]]


def _batches(found: dict[str, Any]) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = [[]]
    size = 0
    for item in found["parts"]:
        length = len(_part_text(item))
        if batches[-1] and size + length > PROMPT_LIMIT:
            batches.append([])
            size = 0
        batches[-1].append(item)
        size += length
    return batches


def _part_text(item: dict[str, Any]) -> str:
    files = "\n".join(f"  {posixpath.basename(entry['file'])} # {entry['says'][:120]}" for entry in item["files"][:SHOWN_PARTS])
    return f"PART {item['name']} uses {', '.join(item['uses']) or 'nothing here'}\n{files}"


def _question(found: dict[str, Any], batch: list[dict[str, Any]], first: bool) -> str:
    purpose = found["purpose"]
    shape = '"parts":{"NAME":{"does":"one sentence that starts with a verb","how":"one or two short sentences"}}'
    overall = '"one_line":"what the project is for","who":"who uses it and when",' if first else ""
    return ("Explain a codebase to a developer who has never seen it. Plain everyday words, short sentences, no marketing words. Say what a "
            "part is for before how it works. Work only from what is below, and don't guess. Return only JSON "
            f"{{{overall}{shape}}} with every part named exactly as given.\n"
            f"PROJECT {found['name']}. {purpose['description']} {purpose['readme']}\n" + "\n".join(map(_part_text, batch)))


class _Check:
    """Read a model's answers. A part it left out is asked for once more, and after that it simply has no words.

    The second answer often holds only what was missing, so what the first one said is kept.
    """

    def __init__(self, names: list[str], first: bool) -> None:
        self.names, self.first, self.asked = names, first, False
        self.words: dict[str, dict[str, str]] = {}
        self.overall: dict[str, str] = {}

    def __call__(self, value: dict[str, Any]) -> str | None:
        """Return what is wrong with the answer, or nothing."""
        if _has_text(value, "one_line", "who"):
            self.overall = {key: value[key].strip() for key in ("one_line", "who")}
        parts = value.get("parts")
        for name in self.names if isinstance(parts, dict) else ():
            if _has_text(parts.get(name), "does", "how"):
                self.words[name] = {key: parts[name][key].strip() for key in ("does", "how")}
        missing = [name for name in self.names if name not in self.words]
        no_start = self.first and not self.overall
        if not no_start and (not missing or (self.asked and self.words)):
            return None
        self.asked = True
        return " ".join([*(["Return one_line and who as text."] if no_start else []),
                         *([f"Return parts with does and how as text for {', '.join(missing)}."] if missing else [])])


def _has_text(item: Any, *keys: str) -> bool:
    return isinstance(item, dict) and all(isinstance(item.get(key), str) and item[key].strip() for key in keys)


def _show(found: dict[str, Any]) -> list[str]:
    purpose, size = found["purpose"], found["size"]
    written = purpose.get("model_written", {})
    lines = [f"{found['name']}. {written.get('one_line') or purpose['description'] or purpose['readme'] or 'Nothing says what it is for.'}"]
    lines += [written["who"]] if written else []
    lines += ["", f"{size['files']:,} files and {size['lines']:,} lines of code in {len(found['parts'])} part{'s' * (len(found['parts']) != 1)}. Tests are left out."]
    if found["ways_in"]:
        lines += ["", "WHERE IT STARTS"]
        for way in found["ways_in"][:SHOWN_FILES]:
            steps = way["parts_in_order"]
            more = f" and {len(steps) - SHOWN_STEPS} more" if len(steps) > SHOWN_STEPS else ""
            lines.append(f"  {way['file']}, {way['what']}. It goes through {', '.join(steps[:SHOWN_STEPS])}{more}.")
    if len(found["parts"]) == 1:
        lines += ["", "FILES, largest first", *_files(found["parts"][0]["files"][:SHOWN_PARTS])]
        lines += [f"  and {more} smaller ones"] if (more := len(found["parts"][0]["files"]) - SHOWN_PARTS) > 0 else []
        return [*lines, *_show_packages(found["packages"]), ""]
    return [*lines, *_show_parts(found["parts"]), *_show_packages(found["packages"]), "",
            "Run seams explain PART to see one part's files, or add --save to keep all of this as JSON."]


def _show_parts(parts: list[dict[str, Any]]) -> list[str]:
    lines = ["", "THE PARTS, most used first"]
    for item in parts[:SHOWN_PARTS]:
        says = item.get("model_written", {}).get("does") or item["says"]
        lines += [f"  {item['name']}, {item['files_count']} file{'s' * (item['files_count'] != 1)}, {item['lines']:,} lines"]
        lines += [f"      {says}"] if says else []
        lines += [f"      Start with {item['start_here']}, because {item['start_here_why']}."]
    if len(parts) > SHOWN_PARTS:
        lines.append(f"  and {len(parts) - SHOWN_PARTS} smaller ones")
    return lines


def _show_packages(packages: dict[str, Any]) -> list[str]:
    inside, later = packages["inside"], packages["once_their_files_sit_together"]
    ready = [item for item in packages["ready"] if not item["name"].endswith((".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs"))]
    lines = ["", "PACKAGES"] if inside or ready or later else []
    lines += [f"  {item['name']} is one already, in {item['folder']}." for item in inside]
    lines += [f"  {item['name']} could be one today, {item['lines']:,} lines." for item in ready]
    for item in later:
        count = sum(map(len, item["moves"].values()))
        lines.append(f"  {item['folder']} could be one after moving {count} file{'s' * (count != 1)}, {item['lines']:,} lines.")
    return lines


def _show_part(item: dict[str, Any]) -> list[str]:
    written = item.get("model_written", {})
    lines = [f"{item['name']}, {item['files_count']} files and {item['lines']:,} lines in {item['folder']}"]
    lines += [says] if (says := written.get("does") or item["says"]) else []
    lines += [written["how"]] if written else []
    lines += ["", f"Start with {item['start_here']}, because {item['start_here_why']}.",
              f"It uses {_and_counts(item['uses'])}.", f"It is used by {_and_counts(item['used_by'])}.", "", "FILES, largest first"]
    return [*lines, *_files(item["files"]), ""]


def _files(entries: list[dict[str, Any]]) -> list[str]:
    return [f"  {entry['file']}, {entry['lines']:,} line{'s' * (entry['lines'] != 1)}. {entry['says']}".rstrip() for entry in entries]


def _and_counts(counts: dict[str, int]) -> str:
    return ", ".join(counts) if counts else "nothing else here"
