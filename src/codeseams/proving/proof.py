"""Prove a move changed nothing with five checks run before and after the moves, and no model."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from codeseams.model_rules.key_guard import scrub
from codeseams.moves.move_paths import source_root
from codeseams.moves.move_python import Move
from codeseams.proving.proof_commands import Ran, compare_output, describe, run_command, tail
from codeseams.proving.proof_cycles import arrow, cycles, import_graph, new_cycles
from codeseams.proving.proof_imports import ImportSnapshot, compare_imports, import_snapshot
from codeseams.proving.proof_js import (
    JsFacts,
    JsSnapshot,
    compare_js_imports,
    compare_js_trees,
    js_after,
    js_snapshot,
    python_moves,
)
from codeseams.proving.proof_trees import compare_trees, tree_snapshot
from codeseams.model_rules.runtime import python_or_empty

CHECKS = ("tests", "syntax trees", "old imports", "cycles", "output commands")
DEFAULT_TIMEOUT = 600
NO_OUTPUT_WARNING = ("Warning. No output_commands are set in [tool.seams.proof], so the proof compared no "
                     "program output.")


Step = tuple[str, Callable[[Path], "Check"]]


class ProofConfigError(Exception):
    """The [tool.seams.proof] settings cannot be used, so apply does not start."""


class ProofNotStarted(Exception):
    """The starting commit fails the tests, so the proof cannot start and apply refuses."""


class ProofInterrupted(KeyboardInterrupt):
    """Ctrl-C arrived while a proof step ran. It names the step so the report can say where it stopped."""

    def __init__(self, step: str) -> None:
        super().__init__(step)
        self.step = step


@dataclass(frozen=True)
class ProofSettings:
    """The developer's proof commands from [tool.seams.proof]."""

    test_command: str | list[str]
    output_commands: tuple[str | list[str], ...] = ()
    timeout: float = DEFAULT_TIMEOUT
    python: str = field(default_factory=python_or_empty)
    import_roots: tuple[str, ...] = ()  # folders Python imports the project from, see scratch_env


@dataclass
class Check:
    """One proof check, its status and the evidence behind it.

    The status is pass, fail or skipped. A step may use another status, such as skipped offline, which fails.
    """

    check: str
    status: str
    evidence: str
    details: list[object] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """Say whether the check fails the proof. Only pass and a plain skipped do not."""
        return self.status not in ("pass", "skipped")

    def as_json(self) -> dict[str, object]:
        """Return the check as plain data, with its facts when it has any."""
        result = {"check": self.check, "status": self.status, "evidence": self.evidence, "details": self.details}
        return {**result, **self.facts} if self.facts else result


@dataclass
class ProofResult:
    """Every check of one proof, in the order they are listed in CHECKS, then any extra steps such as a package's."""

    checks: list[Check]

    @property
    def passed(self) -> bool:
        """Say whether no check failed. Plain skipped checks do not fail the proof."""
        return not any(check.failed for check in self.checks)

    def failed(self) -> list[str]:
        """Return the names of the checks that failed."""
        return [check.check for check in self.checks if check.failed]

    def as_json(self) -> dict[str, object]:
        """Return the proof as plain data, with its model use, which is always none."""
        return {"passed": self.passed, "checks": [check.as_json() for check in self.checks], "model_calls": 0}

    def lines(self) -> list[str]:
        """Return one line per check, then the warning when no output commands were set."""
        rows = [f"  {check.status:<8} {check.check:<16} {check.evidence}" for check in self.checks]
        skipped = any(check.check == "output commands" and check.status == "skipped" for check in self.checks)
        return ["Proof, with no model call.", *rows, *([NO_OUTPUT_WARNING] if skipped else [])]


@dataclass
class Baseline:
    """What the starting commit gave, to compare with the branch tip."""

    tests: Ran
    outputs: list[Ran]
    trees: dict[str, list[str]]
    imports: ImportSnapshot
    cycles: list[frozenset[str]]
    js: JsSnapshot | None = None


def proof_settings(settings: object) -> ProofSettings:
    """Read [tool.seams.proof]. With no test command apply cannot prove anything, so it refuses."""
    table = settings.get("proof", {}) if hasattr(settings, "get") else {}
    if not isinstance(table, Mapping):
        raise ProofConfigError("[tool.seams.proof] must be a table.")
    command = table.get("test_command")
    if command is None:
        raise ProofConfigError("seams apply needs a test command to prove the move. Set test_command in "
                               "[tool.seams.proof] in pyproject.toml, or in [proof] in seams.toml. Nothing was changed.")
    outputs = table.get("output_commands", [])
    if not _is_command(command):
        raise ProofConfigError("[tool.seams.proof] test_command must be a command string or a list of strings.")
    if not isinstance(outputs, list) or not all(_is_command(item) for item in outputs):
        raise ProofConfigError("[tool.seams.proof] output_commands must be a list of command strings.")
    timeout = table.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ProofConfigError("[tool.seams.proof] timeout must be a positive number of seconds.")
    python = table.get("python", None)
    if python is None:
        python = python_or_empty()
    elif not isinstance(python, str) or not python:
        raise ProofConfigError("[tool.seams.proof] python must name a Python interpreter.")
    return ProofSettings(command, tuple(outputs), float(timeout), python)


def scratch_env(work: Path, config: ProofSettings) -> dict[str, str]:
    """Return an environment where Python imports the project from the scratch copy.

    An editable install (`pip install -e .`) points imports at the developer's own folder, so without this the tests
    would run the code from before the change and pass whatever the change did.
    """
    roots = [str(work / root) for root in config.import_roots or import_roots(work)]
    given = [item for item in os.environ.get("PYTHONPATH", "").split(os.pathsep) if item]
    return {**os.environ, "PYTHONPATH": os.pathsep.join([*roots, *given])} if roots else dict(os.environ)


# Projects kept as samples for the tests. Their packages would hide installed ones of the same name.
_SAMPLES = {"fixtures", "fixture", "testdata", "test_data"}


def import_roots(work: Path) -> list[str]:
    """Return the folders this project's Python packages are imported from, src and the top first. Empty without Python."""
    files = [path for path in map(Path, python_files(work)) if not _SAMPLES & set(path.parts[:-1])]
    if not files:
        return []
    packages = {path.parent for path in files if path.name == "__init__.py"}
    tops = {folder.parent.as_posix() for folder in packages if folder.parent not in packages}
    inside = {"/".join(path.parts[:depth]) for path in files if (depth := source_root(work, list(path.parts[:-1])))}
    tops = {top for top in tops if not any(top == root or top.startswith(f"{root}/") for root in inside)} | inside
    first = (["src"] if any(path.parts[0] == "src" for path in files) else []) + ["."]
    return [*first, *sorted(tops - set(first))]


def _is_command(value: object) -> bool:
    """Say whether a value is a non-empty command string or list of strings."""
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, list) and bool(value) and all(isinstance(part, str) for part in value)


def baseline(work: Path, moves: list[Move], config: ProofSettings) -> Baseline:
    """Run the checks on the starting commit. Failing tests there raise ProofNotStarted."""
    tests = run_command(config.test_command, work, config.timeout, env=scratch_env(work, config))
    if not tests.passed:
        raise ProofNotStarted(f"The tests fail on the starting commit, so the proof cannot start. {tests.command} "
                              f"{tests.outcome()}. {tail(tests)}".rstrip(". ") + ".")
    outputs = [run_command(command, work, config.timeout, env=scratch_env(work, config)) for command in config.output_commands]
    python = python_moves(moves)
    js = js_snapshot(work, moves)
    return Baseline(tests, outputs, tree_snapshot(work, python),
                    import_snapshot(work, python, config.python, config.timeout),
                    cycles(_graph(work, js.loads if js else {})), js)


def _graph(work: Path, scripts: dict[str, list[str]]) -> dict[str, list[str]]:
    """Return what each Python file imports when it loads, with what each JS or TS file loads when given."""
    return {**import_graph(work, python_files(work)), **scripts}


class _Once:
    """Read the branch tip's JS and TS facts once, for the checks that need them, and only when they are asked for."""

    def __init__(self, work: Path, moves: list[Move]) -> None:
        self.work, self.moves = work, moves
        self.facts: JsFacts | None = None

    def __call__(self) -> JsFacts | None:
        if self.facts is None:
            self.facts = js_after(self.work, self.moves)
        return self.facts


def verify(work: Path, moves: list[Move], config: ProofSettings, before: Baseline,
           extra: tuple[Step, ...] = (), skip: frozenset[str] = frozenset()) -> ProofResult:
    """Run every check on the branch tip and compare it with the starting commit, then each extra step.

    *skip* leaves out checks that say nothing about this change. A check that crashes fails with the error as its evidence, and Ctrl-C names the check it stopped.
    """
    after = _Once(work, moves)
    steps = (
        lambda: _tests_check(run_command(config.test_command, work, config.timeout, env=scratch_env(work, config))),
        lambda: _trees_check(work, moves, before, after),
        lambda: _imports_check(work, config, before, after),
        lambda: _cycles_check(work, before.cycles, after if before.js else None),
        lambda: _outputs_check(work, config, before.outputs),
    )
    checks = [_guarded(name, step) for name, step in zip(CHECKS, steps) if name not in skip]
    return ProofResult(checks + [_guarded(name, lambda run=run: run(work)) for name, run in extra])


def _guarded(name: str, step: Callable[[], Check]) -> Check:
    """Run one check. A crash becomes a failure of that check, and Ctrl-C becomes ProofInterrupted."""
    try:
        return step()
    except KeyboardInterrupt as error:
        raise ProofInterrupted(name) from error
    except Exception as error:  # noqa: BLE001 - any crash in a check fails that check
        said = f"{type(error).__name__}: {error}".rstrip(". ")
        return Check(name, "fail", f"The {name} check crashed. {said}.", [said])


def _tests_check(after: Ran) -> Check:
    """Pass when the test command exits 0 after the moves, as it did before."""
    if after.passed:
        return Check("tests", "pass", f"{after.command} exited 0 before and after the moves.")
    return Check("tests", "fail", f"{after.command} exited 0 before the moves and {after.outcome()} after. "
                 f"{tail(after)}".rstrip(". ") + ".", [after.command])


def _trees_check(work: Path, moves: list[Move], before: Baseline, after: _Once) -> Check:
    """Pass when every moved definition has the same syntax tree in its new file, in Python and in JS or TS."""
    compared, problems = compare_trees(work, python_moves(moves), before.trees)
    if before.js is not None:
        more, found = compare_js_trees(moves, before.js, after())
        compared, problems = compared + more, problems + found
    if not compared:
        return Check("syntax trees", "skipped", "0 definitions moved, so there was nothing to compare.")
    if problems:
        return Check("syntax trees", "fail", f"{len(problems)} of {compared} moved definitions changed. "
                     f"{'. '.join(problems)}.", problems)
    return Check("syntax trees", "pass", f"{compared} moved definition{_s(compared)} compared, every syntax tree "
                 "is the same.")


def _imports_check(work: Path, config: ProofSettings, baseline: Baseline, after: _Once) -> Check:
    """Pass when every name that imported from its old module still does, as the same object as its new one.

    Python names are imported in a separate Python. JS and TS names are followed through imports and re-exports
    to the definition they lead to, so types count too, and nothing runs.
    """
    before, scripts = baseline.imports, baseline.js.names if baseline.js else []
    if before.broken:
        return Check("old imports", "fail", f"The import check could not run, so nothing could be compared. "
                     f"{'. '.join(before.broken)}.", before.broken)
    count = len(before.names) + len(scripts)
    if not count:
        if before.unchecked:
            return Check("old imports", "skipped", _unchecked(before).lstrip(), list(before.reasons))
        return Check("old imports", "skipped", "0 names to check, because nothing moved.")
    problems = compare_imports(work, before, config.python, config.timeout) if before.names else []
    if scripts:
        problems += compare_js_imports(baseline.js, after())
    if problems:
        return Check("old imports", "fail", f"{len(problems)} of {count} old import{_s(count)} broke. "
                     f"{'. '.join(problems)}.", problems)
    moved = sum(1 for _, _, target in [*before.names, *scripts] if target)
    static = (f" The {len(scripts)} JS and TS name{_s(len(scripts))} were followed to the definition each path "
              "leads to, without running them." if scripts else "")
    return Check("old imports", "pass", f"{count} name{_s(count)} still import{'s' if count == 1 else ''} from the "
                 f"old path. The old and new paths give the same object for {moved} moved name{_s(moved)}."
                 f"{static}{_unchecked(before)}")


def _unchecked(before: ImportSnapshot) -> str:
    """Say which names went unchecked because a package the project needs is not installed, or nothing."""
    if not before.unchecked:
        return ""
    count = before.unchecked
    return (f" {count} name{_s(count)} could not be checked because {'they' if count != 1 else 'it'} would not "
            f"import before the move. {'. '.join(before.reasons)}. If that is a missing package, set python in "
            "[tool.seams.proof] to the project's Python to check them too.")


def _cycles_check(work: Path, before: list[frozenset[str]], after: _Once | None) -> Check:
    """Pass when every import cycle after the moves sits inside a cycle that was there before."""
    facts = after() if after is not None else None
    graph = _graph(work, facts.loads if facts else {})
    added = new_cycles(before, graph)
    after = len(cycles(graph))
    if added:
        return Check("cycles", "fail", f"{len(added)} new import cycle{_s(len(added))}. "
                     f"{'. '.join(arrow(loop) for loop in added)}.", added)
    return Check("cycles", "pass", f"{len(before)} import cycle{_s(len(before))} before and {after} after, "
                 "none new.")


def _outputs_check(work: Path, config: ProofSettings, before: list[Ran]) -> Check:
    """Pass when every output command prints the same stdout and exits the same way after the moves."""
    if not config.output_commands:
        return Check("output commands", "skipped", "No output_commands are set in [tool.seams.proof].")
    problems = []
    for command, earlier in zip(config.output_commands, before):
        difference = compare_output(earlier, run_command(command, work, config.timeout, env=scratch_env(work, config)))
        if difference:
            problems.append(difference)
    count = len(config.output_commands)
    if problems:
        return Check("output commands", "fail", f"{len(problems)} of {count} command{_s(count)} changed. "
                     f"{'. '.join(problems)}.", problems)
    names = ", ".join(describe(command) for command in config.output_commands)
    return Check("output commands", "pass", f"{count} command{_s(count)} gave the same stdout and exit code "
                 f"before and after ({names}).")


def python_files(work: Path) -> list[str]:
    """Return the Python files git tracks in *work*, relative to it."""
    listed = subprocess.run(["git", "ls-files", "-z", "--", "*.py"], cwd=work, capture_output=True, check=True)
    return sorted(path for path in listed.stdout.decode("utf-8").split("\0") if path)


def save(root: Path, result: ProofResult, extra: Mapping[str, object]) -> Path:
    """Write the proof to .seams/proof.json and return its path.

    A .seams/.gitignore that ignores the proof and itself keeps git status as it was, unless one is there already.
    """
    path = root / ".seams" / "proof.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("proof.json\n.gitignore\n", encoding="utf-8")
    path.write_text(scrub(json.dumps({**extra, **result.as_json()}, indent=2)) + "\n", encoding="utf-8")
    return path


def _s(count: int) -> str:
    """Return the plural ending for a count."""
    return "" if count == 1 else "s"
