"""Time seams plan --score on a generated 50,000-line repo with a real local model, for the reference laptops.

Usage: python scripts/time_plan_score.py FOLDER MODEL [RUNS]
FOLDER must be new or empty. MODEL is an Ollama model name such as gemma3:12b, already pulled and loaded.
The script writes the repo, runs seams plan once to save the questions and today's guesses, edits the plan by
hand the way the test does, then times each seams plan --score run and prints the seconds.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path


def function(name: str, lines: int) -> str:
    """Return one function with a known number of lines."""
    body = "".join(f"    step_{index} = {index}\n" for index in range(lines - 2))
    return f"def {name}():\n{body}    return 0\n"


def write_repo(root: Path, model: str) -> None:
    """Write 400 files of about 126 lines in 20 folders, and point Seams at the Ollama model."""
    for number in range(400):
        folder = root / f"area{number % 20}"
        folder.mkdir(parents=True, exist_ok=True)
        functions = "\n".join(function(f"task_{number}_{index}", 24) for index in range(5))
        (folder / f"part{number}.py").write_text(f'"""Part {number} of the system."""\n\n{functions}')
    (root / "pyproject.toml").write_text(f'[tool.seams.model]\nprovider = "ollama"\nmodel = "{model}"\n')


def hand_plan(root: Path) -> None:
    """Replace the plan with 200 modules, each joining two files of one folder."""
    lines = ["version = 1", "seed = 0"]
    for folder in range(20):
        for group in range(10):
            members = []
            for number in (folder + 40 * group, folder + 40 * group + 20):
                members += [f'"area{folder}/part{number}.py::task_{number}_{index}"' for index in range(5)]
            name = f"area{folder}_jobs_{group}"
            lines += ["", "[[module]]", f'name = "{name}"', f'purpose = "Run the jobs of group {name}."',
                      f"members = [{', '.join(members)}]"]
    (root / "seams.plan.toml").write_text("\n".join(lines) + "\n")


def seams(root: Path, *arguments: str) -> float:
    """Run one seams command in the repo and return its wall-clock seconds."""
    start = time.perf_counter()
    finished = subprocess.run([sys.executable, "-m", "codeseams", *arguments], check=False, cwd=root)
    if finished.returncode != 0:
        raise SystemExit(f"seams {' '.join(arguments)} exited {finished.returncode}.")
    return time.perf_counter() - start


def main(arguments: list[str]) -> int:
    """Build the repo, save the questions, then time the re-scoring runs."""
    if len(arguments) not in (2, 3):
        print(__doc__)
        return 2
    root, model = Path(arguments[0]), arguments[1]
    if root.exists() and any(root.iterdir()):
        print(f"{root} is not empty.")
        return 2
    write_repo(root, model)
    print(f"seams plan took {seams(root, 'plan'):.0f} seconds.")
    hand_plan(root)
    times = [seams(root, "plan", "--score") for _ in range(int(arguments[2]) if len(arguments) == 3 else 3)]
    print("seams plan --score took " + ", ".join(f"{value:.0f}" for value in times) + " seconds.")
    return 0 if max(times) < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
