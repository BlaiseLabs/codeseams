"""Decide whether a file opens with a one-line purpose, the same way for Python and JS or TS."""

from __future__ import annotations

import re

_LICENCE = re.compile(r"copyright|licen[cs]e|spdx-license-identifier|\(c\)|©", re.IGNORECASE)
_INNER_END = re.compile(r"[.!?][\"')\]`]*\s")
_LAST_END = re.compile(r"[.!?][\"')\]`]*$")
_LINE_MARKERS = re.compile(r"^\s*(?://+!?|/\*+!?|\*+(?!/))?\s?")


def is_one_sentence(line: str) -> bool:
    """Say whether a line holds exactly one sentence that ends with `.`, `!` or `?`.

    A mark counts as a sentence end only at the end of the line or before a space, so `pyproject.toml` is fine.
    """
    text = line.strip()
    if not any(character.isalpha() for character in text):
        return False
    return bool(_LAST_END.search(text)) and not _INNER_END.search(text)


def first_line(text: str) -> str:
    """Return the first non-empty line of a docstring or comment body."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def docstring_has_purpose(docstring: str | None) -> bool:
    """Say whether a Python module docstring starts with one sentence."""
    return docstring is not None and is_one_sentence(first_line(docstring))


def comments_have_purpose(comments: list[str]) -> bool:
    """Say whether the first leading comment that is not a licence starts with one sentence.

    The comments are the raw `//` and `/* */` comments before the first statement, shebang already left out.
    """
    line = purpose_comment(comments)
    return line is not None and is_one_sentence(line)


def purpose_comment(comments: list[str]) -> str | None:
    """Return the first line of the first leading comment that is not a licence, or None when there is none."""
    for comment in comments:
        body = comment_body(comment)
        if not _LICENCE.search(body):
            return first_line(body)
    return None


def comment_body(comment: str) -> str:
    """Strip `//`, `/*`, `/**`, `*/` and leading `*` markers from a raw comment."""
    text = comment.strip()
    text = text.removesuffix("*/")
    return "\n".join(_LINE_MARKERS.sub("", line, count=1) for line in text.splitlines())
