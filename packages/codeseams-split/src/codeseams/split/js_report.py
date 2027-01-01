"""Work out, with no model, what holds the code of a big JavaScript or TypeScript file in place."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import run_helper
from codeseams.split.js_reasons import FORCE, WHY
from codeseams.split.long_functions import js_long
from codeseams.split.verdict import verdict

BIG_CLASS = 300
GIANT = 300  # a function this long is a problem wherever it sits
_PART_OF_A_TYPE = re.compile(r"\b(Omit|Pick|Partial|Required|Readonly|Record|Mutable|Writable)\s*<")
_TEST_WORDS = (".test.", ".spec.", "__tests__", "/test/", "/tests/")


def js_analyse(root: Path, file: str, only: tuple[str, ...] = ()) -> dict[str, Any]:
    """Return the report on one file, in the shape the Python one has, with its loose top-level pieces as well."""
    tests = test_files(root)
    stem = Path(file).stem
    texts = [(path, _text(root / path)) for path in tests]
    facts = run_helper("split_facts", {
        "path": file, "text": (root / file).read_bytes().decode("utf-8"),
        "tests": [{"path": path, "text": text} for path, text in texts if stem in text]})
    pieces = _judged(facts)
    big = [item for item in facts["classes"] if (item["name"] in only if only else item["lines"] >= BIG_CLASS)]
    names = {item["name"] for item in big}
    pieces = [piece for piece in pieces if not names & set(piece["names"])]
    classes = [_class_row(item, facts) for item in big]
    report = {"file": file, "language": "js", "commonjs": facts["commonjs"], "lines": facts["lines"], "classes": classes,
              "pieces": pieces, "tests_found": len(tests), "swapped_names": {}, "stands_alone": [], "long_functions": js_long(pieces)}
    _sizes(report)
    report["verdict"], report["say"] = verdict(report)
    return report


def used_in_part(root: Path, file: str) -> bool:
    """Say whether TypeScript code somewhere names only part of this file's types, as Pick and Omit do."""
    listed = _tracked(root, (".ts", ".tsx", ".mts", ".cts"))
    texts = [{"path": path, "text": _text(root / path)} for path in listed if path != file]
    stem = Path(file).stem
    likely = [item for item in texts if stem in item["text"] and _PART_OF_A_TYPE.search(item["text"])]
    return bool(likely) and bool(run_helper("split_used_in_part", {"path": file, "files": likely})["partial"])


def _tracked(root: Path, endings: tuple[str, ...]) -> list[str]:
    """List the files git tracks with these endings, or every one in the folder when it isn't a git repository."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=False)
    found = listed.stdout.decode("utf-8").split("\0") if listed.returncode == 0 else _in_folder(root)
    return [path for path in found if path.endswith(endings)]


def _in_folder(root: Path) -> list[str]:
    """List the files under a folder, leaving out installed packages and hidden folders."""
    found = []
    for folder, inside, names in os.walk(root):
        inside[:] = sorted(name for name in inside if name != "node_modules" and not name.startswith("."))
        found += [(Path(folder) / name).relative_to(root).as_posix() for name in sorted(names)]
    return found


def test_files(root: Path) -> list[str]:
    """List the JS and TS test files git tracks."""
    return [path for path in _tracked(root, (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"))
            if any(word in f"/{path}" for word in _TEST_WORDS)]


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if os.path.isfile(path) else ""
    except OSError:
        return ""


def _judged(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """Add the reasons that depend on other pieces. A piece only moves when all it uses can move too."""
    pieces = facts["pieces"]
    home = {name: piece for piece in pieces for name in piece["names"]}
    for piece in pieces:
        if facts["commonjs"]:
            piece["reasons"].setdefault("commonjs", 1)
        if piece["kind"] in ("function", "class") and piece["lines"] >= GIANT:
            piece["reasons"]["giant_function"] = 1
    changed = True
    while changed:
        changed = False
        for piece in pieces:
            stays = [name for name in piece["uses"] if name in home and home[name]["reasons"]]
            if stays and not piece["reasons"]:
                piece["reasons"]["needs_staying"] = len(stays)
                changed = True
    return pieces


def _class_row(item: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Sort a class's methods into those that move as they are, those force gets past and those that stay."""
    stuck = _cannot_be_shared(item["name"], facts) if facts["commonjs"] else set()
    methods = []
    for method in item["methods"]:
        reasons = dict(method["reasons"])
        if stuck & set(method["uses"]):
            reasons["own_def"] = len(stuck & set(method["uses"]))
        kind = "free" if not reasons else "force" if set(reasons) <= set(FORCE) else "own" if "special" in reasons else "person"
        methods.append({**method, "reasons": reasons, "kind": kind})
    return {"name": item["name"], "lines": item["lines"], "methods": methods,
            "free_lines": sum(method["lines"] for method in methods if method["kind"] == "free"),
            "force_lines": sum(method["lines"] for method in methods if method["kind"] == "force")}


def _cannot_be_shared(class_name: str, facts: dict[str, Any]) -> set[str]:
    """In a require() file, name what a helper could never load, the class itself and all that uses it or a reset value."""
    stuck = {class_name}
    changed = True
    while changed:
        changed = False
        for piece in facts["pieces"]:
            held = stuck & set(piece["uses"]) or set(piece["reasons"]) - {"commonjs", "giant_function", "needs_staying"}
            if held and not set(piece["names"]) <= stuck:
                stuck |= set(piece["names"])
                changed = True
    return stuck


def _movable_lines(report: dict[str, Any]) -> int:
    """Count the loose lines worth moving. One piece alone would only be the same pile in another file."""
    movable = [piece["lines"] for piece in report["pieces"] if not piece["reasons"]]
    return sum(movable) if len(movable) > 1 and report["lines"] >= BIG_CLASS else 0


def _sizes(report: dict[str, Any]) -> None:
    """Add how small the file gets, for free and with force, and what holds the rest."""
    methods = [(item["name"], method) for item in report["classes"] for method in item["methods"]]
    loose = report["pieces"]
    held: dict[str, dict[str, Any]] = {}
    rows = [(f"{owner}.{method['name']}", method["lines"], method["reasons"]) for owner, method in methods]
    rows += [(", ".join(piece["names"][:2]) or f"line {piece['line']}", piece["lines"], piece["reasons"]) for piece in loose]
    for name, lines, reasons in rows:
        for reason in ({"special"} if "special" in reasons else reasons):
            seen = held.setdefault(reason, {"methods": 0, "lines": 0, "places": 0, "examples": []})
            seen["methods"] += 1
            seen["lines"] += lines
            seen["places"] += reasons[reason]
            seen["examples"].append((lines, name))
    for seen in held.values():
        seen["examples"] = [name for _, name in sorted(seen["examples"], reverse=True)[:3]]
    report["held"] = {reason: held[reason] for reason in WHY if reason in held}
    report["free_lines"] = sum(item["free_lines"] for item in report["classes"])
    report["force_lines"] = sum(item["force_lines"] for item in report["classes"])
    report["piece_lines"] = _movable_lines(report)
    report["person_lines"] = sum(method["lines"] for _, method in methods if method["kind"] == "person")
    report["outside_big_classes"] = report["lines"] - sum(item["lines"] for item in report["classes"])
    report["after_free"] = report["lines"] - report["free_lines"] - report["piece_lines"]
    report["after_force"] = report["after_free"] - report["force_lines"]
    opened = {name for _, method in methods if method["kind"] == "force" for name in method["opens"]}
    report["force_edits"] = {"hidden": len(opened)}
