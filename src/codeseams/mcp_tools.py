"""Run the three read-only tools seams mcp serves, each result naming the models behind it or none."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from codeseams.scoring import baseline_check
from codeseams.scoring.answer_rules import GUESS_SCHEMA, guess_check
from codeseams.models import ask_json
from codeseams.scoring.score import GUESS_FILE_LIMIT, GUESS_MAX_TOKENS, guess_prompt, ranked_files, source_files

NO_PURPOSE = "Has no one-line purpose yet."
TOOLS = [
    {"name": "find_code", "description": "Find where code lives. Takes a plain question and returns up to 10 files "
                                         "a newcomer should open, in order, each with a line range and a reason.",
     "inputSchema": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
    {"name": "list_modules", "description": "List every module in the repository with its one-sentence purpose.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "check_change", "description": "Check the working tree, or a git ref, with the rules and baseline of "
                                            "seams check. Returns pass or fail with plain reasons. A baseline made "
                                            "with another model is a fail unless the server was started with "
                                            "--allow-model-change.",
     "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}}}},
]


class ToolError(Exception):
    """A tool call that cannot give a result, with the reason in one sentence."""


class Tools:
    """Run the tools for one project. *groups* builds the run's models, or returns None when no model is set.

    *current* names the models set now for check_change, or returns None when no model is set. Only the developer
    who starts the server can pass *allow_model_change*.
    """

    def __init__(self, root: Path, settings: object, groups: Callable[[], Any], warn: Callable[[str], None],
                 current: Callable[[], list[dict[str, Any]] | None] = lambda: None,
                 allow_model_change: bool = False) -> None:
        self.root, self.settings, self._groups, self._warn = root, settings, groups, warn
        self._current, self._allow = current, allow_model_change

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run one tool by name. An unknown name or bad arguments raise ToolError."""
        handlers = {"find_code": self.find_code, "list_modules": self.list_modules, "check_change": self.check_change}
        if name not in handlers:
            raise ToolError(f"There is no tool named {name}.")
        return handlers[name](arguments)

    def find_code(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Ask the guess model which files answer a plain question, the way a score does."""
        question = arguments.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ToolError("find_code needs a plain question.")
        groups = self._groups()
        if groups is None or not groups.has("guess"):
            raise ToolError("find_code needs a model. Set one in [tool.seams.model], or start Ollama or LM Studio.")
        files = self._files()
        answer = ask_json(groups.model("guess"), [{"role": "user", "content": guess_prompt({"question": question},
                                                                                             files)}],
                          schema={"type": "object"}, max_tokens=GUESS_MAX_TOKENS, expect=GUESS_SCHEMA,
                          check=guess_check([file.path for file in files]))
        sizes = {file.path: file for file in files}
        found = [_place(sizes[path], rank) for rank, path in enumerate(ranked_files(answer, files)[:GUESS_FILE_LIMIT], 1)]
        return {"question": question, "files": found, **groups.as_json()}

    def _files(self) -> list[Any]:
        """Return the files a score sees, so tests stay out unless include_tests is set."""
        return source_files(self.root, self._warn, bool(self.settings.get("include_tests", False)))

    def list_modules(self, _: dict[str, Any]) -> dict[str, Any]:
        """List each source file with its one-line purpose. No model is used."""
        files = self._files()
        return {"modules": [{"path": file.path, "purpose": file.purpose or NO_PURPOSE} for file in files], "models": []}

    def check_change(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Check the working tree, or the code at a git ref, against the saved baseline.

        A baseline made with another model gives a fail result whose one reason is the sentence seams check prints.
        """
        ref = arguments.get("ref")
        if ref is not None and not isinstance(ref, str):
            raise ToolError("check_change takes a git ref as text, or nothing for the working tree.")
        gate = {"current": self._current(), "allow_model_change": self._allow}
        if ref:
            return baseline_check.check_ref(self.root, ref, self.settings, self._warn, **gate)
        return baseline_check.check_tree(self.root, self.root, self.settings, self._warn, **gate)


def _place(file: Any, rank: int) -> dict[str, Any]:
    """Describe one file to open, with its whole line range and a one-line reason."""
    reason = file.purpose or f"The guess model would open it {_ordinal(rank)}."
    return {"path": file.path, "lines": f"1-{max(file.lines, 1)}", "reason": reason}


def _ordinal(rank: int) -> str:
    """Say a rank in words people use, such as first or 4th."""
    return {1: "first", 2: "second", 3: "third"}.get(rank, f"{rank}th")
