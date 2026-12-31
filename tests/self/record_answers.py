"""Record answers for the self-check with Claude Haiku when a developer runs this script.

    ./.venv/bin/python tests/self/record_answers.py                      # Claude Haiku through ANTHROPIC_API_KEY
    ./.venv/bin/python tests/self/record_answers.py --command ARGV...    # any command model (prompt on stdin)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from codeseams.models import Anthropic, Recorded
from codeseams.models.command import Command
from codeseams.scoring.score import score_project
from codeseams.model_rules.usage import Counted, Usage

ROOT = Path(__file__).parents[2]
SOURCE_ROOT = ROOT / "src"
RECORDING = Path(__file__).with_name("recorded-answers.json")
MODEL = "claude-haiku-4-5-20251001"
WORKERS = 4  # calls at once, as model_workers does for seams score


def main(argv: list[str]) -> None:
    """Replace the self recording with answers from Claude Haiku, or from the command after --command."""
    temporary = _empty_recording()
    model = Command(argv[1:], timeout=300) if argv[:1] == ["--command"] and argv[1:] else Anthropic(MODEL)
    try:
        plan, guess = (Counted(Recorded(temporary, model), Usage(), workers=WORKERS) for _ in range(2))
        score_project(SOURCE_ROOT, plan, guess, seed=0)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, RECORDING)
    print(f"Recorded self-check answers in {RECORDING.relative_to(ROOT)}.")


def _empty_recording() -> Path:
    """Make a sibling recording so a failed live run cannot erase the last usable one."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=RECORDING.parent, prefix=f".{RECORDING.name}.", delete=False,
    ) as handle:
        handle.write("{}\n")
    return Path(handle.name)


if __name__ == "__main__":
    main(sys.argv[1:])
