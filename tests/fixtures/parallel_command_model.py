"""Answer Seams prompts on stdin the same way every time, and log when each call starts and ends.

The first argument is the log file. Each call appends a start and an end line with a clock reading, so a test can
see how many calls were open at once. Some written questions name their definition, so Seams asks for rewrites.
Guesses open files in an order that depends on the question, so the score is not the same for every question.
"""

import hashlib
import json
import os
import sys
import time

PAUSE_SECONDS = 0.05  # long enough that calls sent together overlap


def token(text: str) -> int:
    """Return a stable number for a text."""
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)


def plan_answer(prompt: str) -> str:
    """Write as many questions as asked, about the listed definitions. One in three names its definition."""
    count = int(prompt.partition("Write ")[2].split()[0])
    names = json.loads(prompt.partition("\nDEFINITIONS\n")[2].partition("\nSOURCE\n")[0])
    questions = []
    for index in range(count):
        name = names[index % len(names)]
        mark = f"{token(name + str(index)):08x}"
        text = f"Where does {name} do case {mark}?" if index % 3 == 0 else f"How does case {mark} behave?"
        questions.append({"question": text, "definition": name})
    return json.dumps({"questions": questions})


def rewrite_answer(prompt: str) -> str:
    """Rewrite a question that named code into a plain one."""
    question = prompt.rpartition("\nQuestion: ")[2].splitlines()[0]
    return json.dumps({"question": f"How does rewritten case {token(question):08x} behave?"})


def ranked(question: str, total: int) -> list[int]:
    """Pick three file numbers for a question, the same ones every time."""
    start = token(question) % total
    return [(start + step) % total + 1 for step in range(min(3, total))]


def guess_answer(prompt: str) -> str:
    """Answer one question with files, or several at once when the prompt asks for guesses by id."""
    tree, _, asked = prompt.partition("\nFILES\n")[2].partition("\nQUESTION\n")
    total = len(tree.splitlines())
    if '"guesses"' not in prompt:
        return json.dumps({"files": ranked(asked.strip(), total)})
    guesses = []
    for line in asked.strip().splitlines():
        ident, _, question = line.partition(": ")
        guesses.append({"id": ident, "files": ranked(question, total)})
    return json.dumps({"guesses": guesses})


def answer(prompt: str) -> str:
    """Pick the answer for the kind of request."""
    if "\nDEFINITIONS\n" in prompt:
        return plan_answer(prompt)
    if prompt.startswith("user: Rewrite this"):
        return rewrite_answer(prompt)
    return guess_answer(prompt)


def log(path: str, what: str) -> None:
    """Append one line to the call log in a single write, so lines from calls at once never mix."""
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{what} {time.monotonic():.6f} {os.getpid()}\n")


def main() -> None:
    """Read one rendered prompt, wait a little, and print one answer."""
    prompt = sys.stdin.read()
    log(sys.argv[1], "start")
    time.sleep(PAUSE_SECONDS)
    reply = answer(prompt)
    log(sys.argv[1], "end")
    print(reply)


if __name__ == "__main__":
    main()
