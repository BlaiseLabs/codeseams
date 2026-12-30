"""Refuse vague module names in a plan and suggest a clearer name from the purpose line, with no model."""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

DEFAULT_VAGUE_NAMES = ("utils", "helpers", "misc", "common", "manager")
STOP_WORDS = frozenset({"a", "an", "the", "of", "for", "and", "to", "in", "that", "which", "it", "its", "them",
                        "they", "their", "this", "these", "those", "each", "every", "all", "any", "some"})
_DETERMINERS = frozenset({"a", "an", "the", "each", "every", "all", "any", "some", "its", "their", "one"})
_SEPARATORS = re.compile(r"[_\-./]+")
# A capital starts a new part after a lower-case letter or digit, and an all-capital run ends before a capital
# that is followed by a lower-case letter (HTTPUtils gives HTTP and Utils). Digits never split on their own.
_CAPITAL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*|[,;]")
_JOINERS = frozenset({"and", "or", "plus", "with", "for", "of", "to", "from", "in", "on", "by", "into", "at", "via",
                      "that", "which", "so", "using", "as", "than", "then", "while", "when", "before", "after"})
_VERBS = frozenset({
    "add", "answer", "apply", "ask", "build", "call", "check", "choose", "clean", "collect", "combine", "compare",
    "compute", "configure", "contain", "control", "convert", "count", "create", "decide", "declare", "decode",
    "define", "delete", "describe", "draw", "drive", "emit", "encode", "expose", "extract", "fetch", "filter",
    "find", "format", "generate", "get", "give", "group", "guess", "handle", "hold", "implement", "import", "join",
    "keep", "list", "load", "log", "make", "manage", "map", "match", "measure", "merge", "move", "name", "offer",
    "open", "parse", "pick", "print", "produce", "prove", "provide", "read", "register", "remove", "render",
    "replace", "report", "resolve", "return", "rewrite", "run", "save", "scan", "score", "send", "serve", "set",
    "show", "sort", "split", "start", "stop", "store", "supply", "support", "tell", "test", "track", "transform",
    "translate", "turn", "update", "validate", "verify", "visit", "walk", "wrap", "write",
})
JS_RESERVED = frozenset({"await", "break", "case", "catch", "class", "const", "continue", "debugger", "default",
                         "delete", "do", "else", "export", "extends", "finally", "for", "function", "if",
                         "import", "in", "instanceof", "let", "new", "return", "super", "switch", "this",
                         "throw", "try", "typeof", "var", "void", "while", "with", "yield"})


def vague_words(settings: Any) -> frozenset[str]:
    """Return the vague-name list from [tool.seams.plan] vague_names, or the default list, lower-cased."""
    plan = settings.get("plan", {}) if settings is not None else {}
    words = plan.get("vague_names", DEFAULT_VAGUE_NAMES) if isinstance(plan, Mapping) else DEFAULT_VAGUE_NAMES
    return frozenset(word.lower() for word in words)


def name_parts(name: str) -> list[str]:
    """Split a module name on _, -, ., / and capital letters."""
    parts = []
    for piece in _SEPARATORS.split(name):
        parts.extend(part for part in _CAPITAL.split(piece) if part)
    return parts


def is_vague(name: str, words: Iterable[str]) -> bool:
    """Say whether the name, or any part of it, equals a listed word with case ignored."""
    listed = {word.lower() for word in words}
    return name.lower() in listed or any(part.lower() in listed for part in name_parts(name))


def suggest_name(purpose: str, words: Iterable[str]) -> str | None:
    """Build a name from the main nouns of the purpose line, or return None when none is usable.

    The leading verb is skipped ("Supplies", "Provides", "Parses"). The rest is cut into noun phrases at commas
    and at joining words such as and, plus, for and with. The first phrase with a usable word gives its last two
    usable words, which are its head noun and the word before it, so "Provides type predicates and text
    utilities" gives type_predicates. Stop words, vague words, keywords and words ending in -ed are not usable.
    """
    listed = {word.lower() for word in words}
    for phrase in _phrases(purpose):
        chosen = [word for word in phrase if _usable(word, listed)][-2:]
        name = "_".join(chosen)
        if name and not is_vague(name, listed):
            return name
    return None


def _phrases(purpose: str) -> list[list[str]]:
    """Cut the purpose line into lower-case noun phrases, dropping a verb that starts the line or a phrase."""
    tokens = [token.lower() for token in _TOKEN.findall(purpose)]
    phrases: list[list[str]] = [[]]
    for index, word in enumerate(tokens):
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if word in (",", ";") or word in _JOINERS:
            phrases.append([])
        elif not phrases[-1] and _is_verb(word, following, leads_line=index == 0):
            continue
        else:
            phrases[-1].append(word)
    return [phrase for phrase in phrases if phrase]


def _is_verb(word: str, following: str, leads_line: bool) -> bool:
    """Say whether a word that starts a phrase is a verb.

    It is one when its stem is a common verb. A -s word that starts the line and comes before a word such as the or
    a also counts, as in "Orchestrates the build".
    """
    stems = {word, word[:-1], word[:-2], word[:-3] + "y" if word.endswith("ies") else word}
    if stems & _VERBS:
        return True
    return leads_line and word.endswith("s") and not word.endswith(("ss", "us", "is")) and following in _DETERMINERS


def _usable(word: str, listed: set[str]) -> bool:
    """Say whether a word can be part of a suggested name."""
    return not (word in STOP_WORDS or _participle(word) or is_vague(word, listed) or keyword.iskeyword(word)
                or word in JS_RESERVED or not word[0].isalpha())


def refusal(name: str, purpose: str, words: Iterable[str], suggestion: str | None = None) -> str:
    """Return the plain-words refusal for one vague module name, the same on every command.

    seams plan may pass a *suggestion* the model gave. Otherwise the suggestion is built from the purpose line.
    """
    head = f"Module {name} is refused because its name is vague."
    text = purpose.strip()
    if not text and suggestion is None:
        return f"{head} Module {name} has no purpose line, so no other name can be suggested."
    quoted = f'Its purpose line is "{text}"' + ("" if text[-1] in ".!?" else ".") if text else "It has no purpose line."
    suggestion = suggestion or suggest_name(text, words)
    if suggestion is None:
        return f"{head} {quoted} No name that is not vague can be built from it."
    return f"{head} {quoted} Try the name {suggestion}, or set allow_vague = true on this module to keep it."


def refusals(modules: Sequence[Any], words: Iterable[str], suggestions: Mapping[str, str] | None = None) -> list[str]:
    """Return one refusal per module with a vague name that the plan does not allow."""
    listed = frozenset(words)
    chosen = suggestions or {}
    return [
        refusal(module.name, module.purpose, listed, chosen.get(module.name))
        for module in modules
        if not getattr(module, "allow_vague", False) and is_vague(module.name, listed)
    ]


def allowed_vague(modules: Sequence[Any], words: Iterable[str]) -> list[str]:
    """Return the vague names the plan allows, in plan order."""
    listed = frozenset(words)
    return [module.name for module in modules if getattr(module, "allow_vague", False) and is_vague(module.name, listed)]


def _participle(word: str) -> bool:
    """Say whether a word reads as a past participle such as shared or related, which describes and never names."""
    return len(word) > 4 and word.endswith("ed") and not word.endswith("eed")
