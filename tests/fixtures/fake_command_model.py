"""Answer Seams prompts on stdin like a chatty command model, with no network.

The first argument N marks about one question in N with the word kindly. A guess for a marked question gets a
prose answer with no JSON, the way a real model sometimes answers.
"""

import hashlib
import json
import sys


def plan_answer(prompt: str, every: int) -> str:
    """Write as many questions as asked, about the listed definitions, marking some with kindly."""
    count = int(prompt.partition("Write ")[2].split()[0])
    names = json.loads(prompt.partition("\nDEFINITIONS\n")[2].partition("\nSOURCE\n")[0])
    questions = []
    for index in range(count):
        name = names[index % len(names)]
        token = hashlib.sha256(f"{name}/{index}".encode()).hexdigest()[:8]
        marked = int(token, 16) % every == 0
        text = f"How does case {token} behave{', kindly' if marked else ''}?"
        questions.append({"question": text, "definition": name})
    return "Here are your questions.\n" + json.dumps({"questions": questions})


def guess_answer(prompt: str) -> str:
    """Open the first listed file, or answer in prose for a marked question."""
    question = prompt.rpartition("\nQUESTION\n")[2]
    if "kindly" in question:
        return "I would start with the main module and then look around the helpers."
    tree = prompt.partition("\nFILES\n")[2].partition("\nQUESTION\n")[0]
    return json.dumps({"files": [int(tree.splitlines()[0].partition(" ")[0])]})


def main() -> None:
    """Read one rendered prompt and print one answer."""
    prompt = sys.stdin.read()
    every = int(sys.argv[1])
    print(plan_answer(prompt, every) if "\nDEFINITIONS\n" in prompt else guess_answer(prompt))


if __name__ == "__main__":
    main()
