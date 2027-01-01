"""Check that Seams can find its way around its own implementation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from codeseams.models import ModelError, Recorded
from codeseams.scoring.score import ScoreError, score_project

ROOT = Path(__file__).parents[2]
SOURCE_ROOT = ROOT / "src"
RECORDING = Path(__file__).with_name("recorded-answers.json")
RECORD_COMMAND = "./.venv/bin/python tests/self/record_answers.py"
STALE_RECORDING = f"Self recording is stale. Record it again with `{RECORD_COMMAND}`."


@pytest.mark.parametrize("folder", [SOURCE_ROOT, ROOT / "packages"], ids=lambda folder: folder.name)
def test_structure_facts_keep_the_implementation_within_the_default_limits(folder: Path) -> None:
    """The installed command reports no structural problems in Seams source, in the main package or the small ones."""
    completed = subprocess.run(
        [sys.executable, "-m", "codeseams", "score", "--facts", "--json"],
        cwd=folder,
        capture_output=True,
        check=False,
        encoding="utf-8",
    )

    assert completed.returncode == 0, completed.stderr
    facts = json.loads(completed.stdout)
    assert facts["functions_over_complexity"] == []
    assert facts["functions_over_line_limit"] == []
    assert facts["files_without_purpose"] == []
    assert facts["vague_module_names"] == []


def test_guessing_score_for_seams_uses_only_recorded_answers() -> None:
    """The self score is deterministic and records the model that made it."""
    try:
        report = score_project(SOURCE_ROOT, Recorded(RECORDING), Recorded(RECORDING), seed=0)
    except (ModelError, ScoreError) as error:
        if "no recorded answer" in str(error).lower():
            raise AssertionError(STALE_RECORDING) from None
        raise

    assert report["usable_question_count"] > 0
    assert report["question_count"] > 0
    assert report["held_out_score"]["asked_question_count"] > 0
    assert report["model"] == "recorded"
