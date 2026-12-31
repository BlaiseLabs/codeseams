"""Test the held-out newcomer guessing score with recorded model replies."""

from pathlib import Path

import pytest

from codeseams.models import Recorded
from codeseams.scoring.score import ScoreError, SourceFile, guess_all, guess_prompt, ranked_files, score_project


def test_score_uses_recorded_answers_and_scores_a_small_held_out_set(tmp_path: Path) -> None:
    """Ten usable questions give a score. At least 10 are held out, so all ten are, and no planning score is left."""
    (tmp_path / "alpha.py").write_text('"""Prepare incoming data."""\n\ndef do_work():\n    return 1\n')
    answers = Path(__file__).parent / "fixtures" / "score-recorded.json"

    report = score_project(tmp_path, Recorded(answers), Recorded(answers), seed=4)

    assert report["question_count"] == 10
    assert report["held_out_score"]["question_count"] == 10 and report["planning_score"] is None
    assert report["first_file_share"] == 1
    assert report["median_lines_read"] == 4
    assert report["model"] == "recorded"


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("alpha.py", "def do_work():\n    return 1\n"),
        ("alpha.js", "export function doWork() { return 1; }\n"),
    ],
)
def test_score_reuses_matching_guesses_for_python_and_javascript(
    tmp_path: Path, path: str, source: str,
) -> None:
    """A second unchanged score makes no guess calls, regardless of the repository language."""
    (tmp_path / path).write_text(source)

    class Guesser:
        """Return the sole file first and count each request."""

        name = "stub"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, *_: object, **__: object) -> str:
            self.calls += 1
            return '{"files":[1]}'

    questions = lambda _: [
        {"id": f"q{number}", "question": f"How does case {number} work?", "answer_file": path, "definition":
         "do_work" if path.endswith(".py") else "doWork"} for number in range(10)
    ]
    model, memory = Guesser(), {}
    first = score_project(tmp_path, None, model, questions=questions, guess_memory=memory)
    calls = model.calls
    second = score_project(tmp_path, None, model, questions=questions, guess_memory=memory)

    assert calls == 10 and model.calls == calls
    assert first["held_out_score"] == second["held_out_score"]


def test_guess_batch_ranks_five_questions_in_one_model_call() -> None:
    """The local-model path sends one tree for five questions, not five copies."""
    class BatchingGuesser:
        name = "stub"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, messages: object, **_: object) -> str:
            self.calls += 1
            prompt = messages[0]["content"]  # type: ignore[index]
            ids = [line.split(":", 1)[0] for line in prompt.split("\nQUESTION\n", 1)[1].splitlines()]
            return '{"guesses":[' + ",".join(f'{{"id":"{item}","files":[1]}}' for item in ids) + "]}"

    files = [SourceFile("alpha.py", 3, "Do one thing.", (), "")]
    questions = [{"id": f"q{number}", "question": "Where is it?", "answer_file": "alpha.py"}
                 for number in range(10)]
    model = BatchingGuesser()

    results = guess_all(model, questions, files, batch_size=5)

    assert model.calls == 2
    assert [result["lines_read"] for result in results] == [3] * 10


def test_terminal_marks_only_a_reduced_usable_sample(capsys: pytest.CaptureFixture[str]) -> None:
    """A full target is not described as a reduced ``based on`` score."""
    from codeseams.cli import _print_score

    report = {
        "question_count": 30,
        "asked_question_count": 30,
        "unusable": [],
        "usable_question_count": 100,
        "median_lines_read": 4,
        "first_file_share": 1.0,
        "missed_share": 0.0,
        "model": "recorded",
        "questions": [],
    }

    _print_score(report)

    assert "Scored 30 held-out questions" in capsys.readouterr().out


def test_score_requires_ten_usable_questions(tmp_path: Path) -> None:
    """The minimum applies before the seeded holdout is selected."""
    (tmp_path / "alpha.py").write_text("def do_work():\n    return 1\n")

    class NineQuestions:
        """Return a deliberately too-small valid planning response."""

        name = "stub"

        def complete(self, *_: object, **__: object) -> str:
            return '{"questions": [' + ",".join(
                '{"question":"How does this behave?","file":"alpha.py","definition":"do_work"}' for _ in range(9)
            ) + "]}"

    with pytest.raises(ScoreError, match="only 9 usable questions"):
        score_project(tmp_path, NineQuestions(), NineQuestions())


def test_planner_cannot_select_a_file_that_was_not_drawn(tmp_path: Path) -> None:
    """Only line-weighted candidate files may anchor planned questions."""
    (tmp_path / "alpha.py").write_text("def do_work():\n    return 1\n")
    (tmp_path / "beta.py").write_text("def hidden_work():\n    return 1\n")

    class WrongFile:
        """Always anchor the question in a file outside the requested sample."""

        name = "stub"

        def complete(self, *_: object, **__: object) -> str:
            return (
                '{"questions": [' + ",".join(
                    '{"question":"How does this behave?","file":"beta.py","definition":"hidden_work"}'
                    for _ in range(10)
                ) + "]}"
            )

    # Seed 0 draws alpha alone when asked for one candidate.  Checking the
    # helper directly keeps this assertion about the candidate boundary.
    from codeseams.scoring.score import _usable_questions, source_files

    files = list(source_files(tmp_path))
    assert _usable_questions(
        [{"question": "How does this behave?", "file": "beta.py", "definition": "hidden_work"}],
        files, [files[0]], WrongFile(),
    ) == []


def test_one_pattern_finds_the_same_names_as_one_search_per_name() -> None:
    """The compiled pattern for all names matches exactly where a whole-word search for any one name does."""
    import re

    from codeseams.scoring.score import SourceFile, _leaks_name

    files = [SourceFile("pkg/part.py", 3, "", ("part1", "$cache", "loadAll", "a_b"), ""),
             SourceFile("web/part1.js", 3, "", ("load",), "")]
    names = {"pkg", "part.py", "part", "web", "part1.js", "part1", "$cache", "loadAll", "a_b", "load"}
    questions = ["Where is part 1 kept?", "Who calls PART1 first?", "What does loadAllNow do?", "Is $cache used?",
                 "How do we load everything?", "Where is a_bc set?", "What does a_b mean?", "Read web/part1.js",
                 "Nothing here matches."]
    for question in questions:
        expected = any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question, re.IGNORECASE) for name in names)
        assert _leaks_name(question, files) is expected, question


def test_a_guess_names_files_by_number_and_a_copied_path_still_counts() -> None:
    """The guess prompt numbers the files from 1. Numbers, digit strings and listed paths all name files."""
    files = [SourceFile(path, 10, "", (), "") for path in ("a.py", "b.py", "c.py")]
    prompt = guess_prompt({"question": "Where?"}, files)

    assert "\nFILES\n1 a.py\n2 b.py\n3 c.py\nQUESTION\n" in prompt and '{"files":[3,1]}' in prompt
    answer = {"files": [3, "1", "b.py", 3, 0, 4, True, "z.py", None]}
    assert ranked_files(answer, files) == ["c.py", "a.py", "b.py"]
    assert ranked_files({"files": "a.py"}, files) == []
