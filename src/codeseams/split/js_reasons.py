"""Say what can hold code in place in a big JavaScript or TypeScript file, and what a forced edit gets past."""

from __future__ import annotations

# Each reason has a short name and one or two sentences for someone who has never met it.
WHY = {
    "special": (
        "the class's own core", "The constructor and the values the class keeps. This is where a reader expects them.",
    ),
    "hidden": (
        "uses a private or protected member", (
            "TypeScript only lets the class itself touch these, and a helper is another class. They work the same "
            "when run."
        ),
    ),
    "hash_private": (
        "uses a #private member", "JavaScript itself ties these to the class they are written in.",
    ),
    "accessor": (
        "a getter or setter", "TypeScript gives no way to say what object a getter in a helper belongs to.",
    ),
    "field_function": (
        "a function kept in a field", "It is made again for each object, in order, while the object is built.",
    ),
    "decorated": (
        "has a decorator", "The decorator runs on the class it is written in and may record it.",
    ),
    "own_type": (
        "promises to return its own type", "Inside a helper that type would mean the helper.",
    ),
    "own_file": (
        "tied to this file", (
            "It sets a value that lives in this file, or uses the file's own address. Another file can't do "
            "either."
        ),
    ),
    "super": (
        "calls super for another of its methods", "The parent's version would no longer be the next one found.",
    ),
    "read_as_text": (
        "a test reads its source as text", (
            "A test opens this file and looks for this code inside it. The code would still work, but that test "
            "would fail, and Seams never edits tests."
        ),
    ),
    "own_def": (
        "uses something that can't leave the file", "Files that load each other with require() see each other half loaded.",
    ),
    "giant_function": (
        "one very long function", (
            "Moving it whole would only move the problem, and its parts share its values, so breaking it up is a rewrite. "
            "The map below shows what is inside."
        ),
    ),
    "default_export": (
        "the file's main export", "Other code expects this file itself to hold it.",
    ),
    "loose": (
        "runs when the file loads", "This code does its work in order, as the file is read.",
    ),
    "commonjs": (
        "loaded with require()", "Seams can move methods out of such a class, but not yet loose functions.",
    ),
    "needs_staying": (
        "uses something that stays", "Moving it would make two files that need each other.",
    ),
}
FORCE = {
    "hidden": "drop the word private or protected from the members both sides use, which only TypeScript reads",
}
