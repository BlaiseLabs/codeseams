"""Answer seams models test guesses on stdin with the sample's answer key, in the mode a file names, with no network.

The first argument is a file holding the mode, so one model config can fail a test and later pass one.
right    names the answer file first on both layouts.
invert   names a test file on the better layout, a miss, and the answer file first on the worse one.
first    names the first listed file, whatever the question.
prose    answers in words with no JSON.
die-N    answers right for N calls, then exits 1 with an error on stderr.
Prompts that are not sample guesses, such as question writing, go to fake_command_model.py.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "src"), str(HERE)]

import json

from fake_command_model import plan_answer

from codeseams.model_commands.model_sample import SAMPLES, load_sample


def answer_key() -> dict[str, dict[str, str]]:
    """Map each sample question to its answer file in both layouts and both spellings, by layout file paths."""
    key: dict[str, dict[str, str]] = {}
    for language in SAMPLES:
        sample = load_sample(language)
        for question in sample.questions:
            key.setdefault(question["question"], {})[question["better_file"]] = "better"
            key[question["question"]][question["worse_file"]] = "worse"
    return key


def guess(prompt: str, mode: str) -> str:
    """Answer one guess prompt in the given mode."""
    lines = prompt.partition("\nFILES\n")[2].partition("\nQUESTION\n")[0].splitlines()
    tree = [line.partition(" ")[2].partition(" # ")[0] for line in lines]
    question = prompt.rpartition("\nQUESTION\n")[2].strip()
    homes = answer_key().get(question)
    if mode == "prose":
        return "I would open the main module first and then look around."
    if mode == "first" or homes is None:
        return json.dumps({"files": [1]})
    answer = next(number for number, path in enumerate(tree, 1) if path in homes)
    layout = homes[tree[answer - 1]]
    if mode == "invert" and layout == "better":
        return json.dumps({"files": [number for number, path in enumerate(tree, 1) if "test" in path][:1]})
    return json.dumps({"files": [answer]})


def main() -> None:
    """Read one rendered prompt and print one answer."""
    prompt = sys.stdin.read()
    mode_file = Path(sys.argv[1])
    mode = mode_file.read_text().strip()
    if mode.startswith("die-"):
        left = int(mode.removeprefix("die-"))
        if left <= 0:
            sys.exit("the model server went away")
        mode_file.write_text(f"die-{left - 1}")
        mode = "right"
    print(plan_answer(prompt, 1_000_000) if "\nDEFINITIONS\n" in prompt else guess(prompt, mode))


if __name__ == "__main__":
    main()
