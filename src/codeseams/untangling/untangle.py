"""Ask the plan model to split one function and keep the split only within budget, with tests and output unchanged."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from codeseams.models.answer_check import checked_answer
from codeseams.proving.proof import ProofSettings, proof_settings
from codeseams.proving.proof_commands import Ran, compare_output, run_command, tail
from codeseams.untangling.untangle_measure import Measure, NotParsed, measure
from codeseams.untangling.untangle_target import Target

MAX_ATTEMPTS = 3
EXPECT = {"type": "object", "required": ["code"], "properties": {"code": {"type": "string", "minLength": 1}}}
SYSTEM = ("You split one long function into smaller functions that do exactly the same thing. Keep the function's "
          "name and parameters so every caller still works, and put each new helper function right after it. Change "
          "nothing else. Answer with only a JSON object {\"code\": \"...\"} whose code replaces the function, the "
          "rewritten function first and then its helpers.")


class Refused(Exception):
    """Untangle cannot start, such as when the tests already fail, so nothing is asked or changed."""


@dataclass(frozen=True)
class Budget:
    """The limits every new or changed function must keep, from max_complexity and max_function_lines."""

    complexity: int
    lines: int

    def reasons(self, functions: list[Measure]) -> list[str]:
        """Name each function over a limit with its numbers, such as parse_args has complexity 18, limit 15."""
        found = []
        for item in functions:
            if item.complexity > self.complexity:
                found.append(f"{item.name} has complexity {item.complexity}, limit {self.complexity}")
            if item.lines > self.lines:
                found.append(f"{item.name} has {item.lines} lines, limit {self.lines}")
        return found


@dataclass
class Outcome:
    """What the attempts gave. *rejected* holds each rejected attempt's reasons, *functions* the kept ones."""

    rejected: list[list[str]] = field(default_factory=list)
    functions: list[Measure] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        """Say whether an attempt passed every check and its code was kept."""
        return bool(self.functions)


def untangle_proof(settings: object) -> ProofSettings:
    """Read [tool.seams.proof] for untangle, where the test command may be left out. It is then None."""
    table = settings.get("proof", {}) if hasattr(settings, "get") else {}
    if isinstance(table, Mapping) and table.get("test_command") is None:
        # The shared reader checks every other key, so it is given a stand-in test command and that is dropped.
        return replace(proof_settings({"proof": {**table, "test_command": "true"}}), test_command=None)
    return proof_settings(settings)


class Untangler:
    """Runs the attempts on one target. The file is written only to run the proof, and put back when it fails."""

    def __init__(self, root: Path, target: Target, budget: Budget, proof: ProofSettings, model: object) -> None:
        self.root, self.target, self.budget, self.proof, self.model = root, target, budget, proof, model
        self.path = root / target.path
        self.original = self.path.read_bytes()
        self.outputs: list[Ran] = []

    def start(self) -> None:
        """Run the tests and output commands on the code as it is. Failing tests mean nothing can be proven."""
        if self.proof.test_command is not None:
            tests = run_command(self.proof.test_command, self.root, self.proof.timeout)
            if not tests.passed:
                raise Refused(f"The tests fail before any change ({tests.outcome()}, {tail(tests) or 'no output'}), "
                              "so a split could not be proven. Nothing was changed.")
        self.outputs = [run_command(command, self.root, self.proof.timeout) for command in self.proof.output_commands]

    def run(self) -> Outcome:
        """Make up to 3 attempts, each one model call plus its checks, feeding each rejection into the next."""
        outcome = Outcome()
        for _ in range(MAX_ATTEMPTS):
            kept, reasons = self.attempt(outcome.rejected)
            if kept is not None:
                outcome.functions = kept
                return outcome
            outcome.rejected.append(reasons)
        return outcome

    def attempt(self, rejected: list[list[str]]) -> tuple[list[Measure] | None, list[str]]:
        """Ask once, then check the budget and the proof. Return the kept functions, or None and every reason."""
        answer = self.model.complete(self.messages(rejected), schema=EXPECT, max_tokens=4096, temperature=0)
        value, error = checked_answer(answer, EXPECT, None)
        if value is None:
            return None, [f"The answer could not be used. {error.rstrip('.')}"]
        text, filled = self.target.splice(value["code"])
        try:
            found = measure(self.target.path, text)
        except NotParsed as problem:
            return None, [f"The proposal does not parse, {problem}"]
        checked = [item for item in found.values() if item.start in filled]
        reasons = self.budget.reasons(checked)
        if self.target.name not in found:
            reasons.insert(0, f"The proposal has no function named {self.target.name}, so its callers would break")
        reasons = reasons or self.prove(text)
        return (None, reasons) if reasons else (checked, [])

    def prove(self, text: str) -> list[str]:
        """Write the split, run the tests and output commands, and put the file back when any of them fails."""
        self.path.write_bytes(text.encode("utf-8"))
        try:
            reasons = self._proof_reasons()
        except BaseException:
            self.path.write_bytes(self.original)
            raise
        if reasons:
            self.path.write_bytes(self.original)
        return reasons

    def _proof_reasons(self) -> list[str]:
        """Run the proof commands on the written split and say what failed."""
        reasons = []
        if self.proof.test_command is not None:
            tests = run_command(self.proof.test_command, self.root, self.proof.timeout)
            if not tests.passed:
                reasons.append(f"The tests failed after the split ({tests.outcome()}, {tail(tests) or 'no output'})")
        for command, before in zip(self.proof.output_commands, self.outputs):
            difference = compare_output(before, run_command(command, self.root, self.proof.timeout))
            if difference:
                reasons.append(f"The output changed. {difference}")
        return reasons

    def messages(self, rejected: list[list[str]]) -> list[dict[str, str]]:
        """Write the request, with every earlier rejection so the next attempt can fix it."""
        ask = (f"File {self.target.path}. Function {self.target.name}. Every function in your code must have "
               f"cognitive complexity {self.budget.complexity} or less and {self.budget.lines} lines or less, not "
               f"counting blank lines, comments and docstrings.\n\n{self.target.source()}")
        for number, reasons in enumerate(rejected, start=1):
            ask += f"\n\nAttempt {number} was rejected. {'. '.join(reasons)}."
        return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ask}]
