"""Split the big classes of one JavaScript or TypeScript file with the Node helper, and check nothing was lost."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from codeseams.js_files.js_helper import run_helper
from codeseams.split.js_report import used_in_part
from codeseams.split.propose import fix, prompt
from codeseams.split.reasons import SplitRefused

MIN_FREE = 120  # a class with less than this to move is left alone

Ask = Callable[[str], dict[str, Any]]


def js_propose(root: Path, report: dict[str, Any], forced: bool, ask: Ask) -> list[dict[str, Any]]:
    """Have the plan model group each big class's methods by job, then keep only what can really move."""
    plans = []
    for item in report["classes"]:
        allowed = {"free", "force"} if forced else {"free"}
        rows = [{**method, "stays": method["kind"] not in allowed} for method in item["methods"]]
        if sum(row["lines"] for row in rows if not row["stays"]) < MIN_FREE:
            continue
        folder = Path(report["file"]).parent.as_posix()
        answer = ask(prompt(item["name"], report["file"], item["lines"], rows) + _style(root, report["file"]))
        parts, notes = fix(answer, rows, folder)
        if parts:
            plans.append({"file": report["file"], "class": item["name"], "notes": notes,
                          "parts": [_js_part(root, report["file"], part) for part in parts]})
    return plans


def _style(root: Path, file: str) -> str:
    return "\nThis is JavaScript or TypeScript. Name each module the way these files are named, such as " + \
        ", ".join(sorted(path.stem for path in (root / file).parent.glob(f"*{Path(file).suffix}"))[:8]) + ".\n"


def _js_part(root: Path, file: str, part: dict[str, Any]) -> dict[str, Any]:
    """Give a part the original file's suffix and, when its folder writes names with dashes, dashes too."""
    path = Path(part["module"])
    return {"file": free_name(root, file, path.stem), "name": part["name"], "doc": part["doc"], "methods": part["methods"]}


def free_name(root: Path, file: str, stem: str) -> str:
    """Return a new file name next to *file*, written like its neighbours, that nothing has yet."""
    path = root / file
    names = [other.stem for other in path.parent.glob(f"*{path.suffix}")]
    dashes = sum("-" in name for name in names)
    camel = sum(bool(re.search(r"[a-z][A-Z]", name)) for name in names)
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower().replace("-", "_").split("_")
    if dashes >= camel:
        written = "-".join(words)
    else:
        first = path.stem[:1].isupper()
        written = "".join(word.title() if first or index else word for index, word in enumerate(words))
    while (path.parent / f"{written}{path.suffix}").exists():
        written += "-part" if dashes >= camel else "Part"
    return (Path(file).parent / f"{written}{path.suffix}").as_posix()


def js_split(root: Path, plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Carry out each class's plan in *root*, checking every member is still there with the same code."""
    done = []
    for plan in plans:
        path = root / plan["file"]
        text = path.read_bytes().decode("utf-8")
        shared = free_name(root, plan["file"], f"{path.stem}_shared")
        answer = run_helper("split_class", {"path": plan["file"], "text": text, "class": plan["class"],
                                            "parts": plan["parts"], "shared": shared,
                                            "partial": used_in_part(root, plan["file"])})
        if "problem" in answer:
            raise SplitRefused(str(answer["problem"]))
        after = [{"path": name, "text": body} for name, body in answer["files"].items()]
        checked = run_helper("split_check", {"before": {"path": plan["file"], "text": text}, "after": after,
                                             "class": plan["class"], "parts": [part["name"] for part in plan["parts"]]})
        for item in after:
            (root / item["path"]).write_bytes(item["text"].encode("utf-8"))
        done.append({**plan, "files": sorted(answer["files"]), "edits": answer["edits"], "exported": answer["exported"],
                     "members": checked["members"], "problems": checked["problems"]})
    return done


def check_pieces(root: Path, file: str, before: str, files: list[str], classes: list[dict[str, Any]]) -> dict[str, Any]:
    """Check that every loose definition is still there once with the same code, and still exported from *file*."""
    after = [{"path": path, "text": (root / path).read_bytes().decode("utf-8")} for path in [file, *files]]
    skip = [name for item in classes for name in (item["class"], *(part["name"] for part in item["parts"]))]
    return run_helper("split_check_pieces", {"before": {"path": file, "text": before}, "after": after, "skip": skip})
