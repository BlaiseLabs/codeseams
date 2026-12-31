"""Run the rules seams check runs on a tree, against the saved baseline, for the command and the MCP check tool."""

from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from codeseams.scoring import baseline
from codeseams.scoring.structure import collect_facts

NO_BASELINE = "There is no baseline yet, so no structure problem is compared. Run seams baseline to record one."


class RefError(Exception):
    """A git ref that cannot be read."""


def check_tree(
    project: Path, tree: Path, settings: object, warn: Callable[[str], None] | None = None,
    current: list[dict[str, Any]] | None = None, allow_model_change: bool = False, with_map: bool = True,
) -> dict[str, Any]:
    """Check *tree* with the rules of seams check and the baseline saved in *project*.

    *current* names the models set now, or is None when no model is set. A baseline made with another model is
    refused as a fail result with one reason and nothing compared, unless *allow_model_change* is true. The result
    names the models the baseline recorded, never the ones configured now. A broken baseline raises BaselineError
    and a broken workspace config raises PackageMapError. *with_map* false leaves the package map to the caller.
    """
    from codeseams.model_rules.model_change import gate

    result: dict[str, Any] = {"new_problems": [], "resolved_problems": [], "models": []}
    if not baseline.exists(project):
        return _finish(result, _map_reasons(tree, with_map), note=NO_BASELINE)
    saved = baseline.read(project)
    decided = gate(saved, current, allow_model_change)
    result["models"] = baseline.recorded_models(saved)
    if decided.status != "no_model":
        result["model_change"] = decided.as_json()
    if decided.status == "refused":
        return _finish(result, [decided.sentence], refused=decided.sentence)
    new, resolved = baseline.compare(saved, baseline.problems(collect_facts(tree, settings, warn)))
    result.update(new_problems=new, resolved_problems=resolved)
    return _finish(result, _map_reasons(tree, with_map) + [f"New problem. {baseline.describe(item)}." for item in new])


def _map_reasons(tree: Path, wanted: bool) -> list[str]:
    """Return the reasons the package map check fails, or none when it passes or is not *wanted*."""
    from codeseams.package_map.package_map_check import check_map, render_check

    if not wanted:
        return []
    mapped = check_map(tree)
    return [] if mapped.passed else render_check(mapped)


def _finish(result: dict[str, Any], reasons: list[str], **extra: str) -> dict[str, Any]:
    """Set pass or fail from the reasons, and add a note or a refusal."""
    result.update(extra, result="pass" if not reasons else "fail", reasons=reasons)
    return result


def render(result: dict[str, Any]) -> list[str]:
    """Say the baseline part of a check in plain lines, ending with the models the baseline names."""
    from codeseams.model_rules.model_names import lines as model_lines

    if "note" in result:
        return []
    change = result.get("model_change", {})
    lines = [f"New problem. {baseline.describe(item)}." for item in result["new_problems"]]
    lines += [f"Resolved. {baseline.describe(item)}." for item in result["resolved_problems"]]
    count = len(result["new_problems"])
    lines.append(f"{count} new problem{'s' if count != 1 else ''} beyond the baseline in "
                 f"{baseline.BASELINE_FILE.as_posix()}." if count else
                 f"No new problem beyond the baseline in {baseline.BASELINE_FILE.as_posix()}.")
    if change.get("status") == "allowed":
        lines.append(change["sentence"])
    lines.append("The baseline was scored by these models.")
    return lines + model_lines(result["models"])


def check_ref(project: Path, ref: str, settings: object, warn: Callable[[str], None] | None = None,
              **gate: Any) -> dict:
    """Check the code at a git ref, read with git archive into a temporary folder, so the project tree is untouched.

    *gate* takes the current models and allow_model_change, as check_tree does.
    """
    with tempfile.TemporaryDirectory(prefix="seams-ref-") as folder:
        _extract(project, ref, Path(folder))
        return check_tree(project, Path(folder), settings, warn, **gate)


def _extract(project: Path, ref: str, folder: Path) -> None:
    """Write the files of *ref* into *folder*. A ref git cannot read raises RefError."""
    if ref.startswith("-"):
        raise RefError(f"{ref} is not a git ref.")
    done = subprocess.run(["git", "archive", "--format=tar", ref], cwd=project, capture_output=True, check=False)
    if done.returncode != 0:
        raise RefError(f"git cannot read the ref {ref}.")
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        if hasattr(tarfile, "data_filter"):
            archive.extractall(folder, filter="data")
            return
        # Older Pythons have no extraction filter. git archive writes plain files and folders, so keep only those.
        safe = [member for member in archive.getmembers() if (member.isfile() or member.isdir())
                and not member.name.startswith(("/", "..")) and ".." not in Path(member.name).parts]
        archive.extractall(folder, members=safe)
