"""Say what can hold code in place in a big file, and which of those a forced edit gets past."""

from __future__ import annotations


class SplitRefused(Exception):
    """The split cannot be made without changing what the program does, so nothing was changed."""


WHY = {
    "special": ("the class's own core", "__init__ and the other special methods. This is where a reader expects them."),
    "swapped": ("tests swap a name they use", (
        "The tests replace a name inside this file while they run. A moved method "
        "would look the name up in its new file and miss the swap, and the test could pass without testing anything.")),
    "hands_self": ("hands the whole object to other code", (
        "The code that receives it expects the whole class. It would "
        "still work when run, but type checkers would see only the helper and report errors.")),
    "super": ("calls super()", (
        "super() depends on which class the method is written in. Moving it can change which "
        "method runs next.")),
    "private": ("uses a private double-underscore name", (
        "Python ties the name to the class it is written in, so it "
        "would stop matching after a move.")),
    "own_file": ("tied to this file by a value that gets reset, or by __name__", (
        "It reads or resets a value of this file that changes while running, or uses the file's "
        "own name (a logger, say). From another file it would change or name something else, "
        "and nothing would complain.")),
    "private_global": ("reads a private double-underscore name of the file", (
        "Python rewrites the name after whichever class "
        "the code sits in, so from a helper it would look for something that doesn't exist.")),
    "globals_call": ("asks for everything in this file with globals()", (
        "From another file it would get that file's names "
        "instead.")),
    "name_taken": ("already uses this file's name for something else", (
        "A forced edit would read names through the file "
        "(core.x), but the method has its own thing called that.")),
    "own_type": ("builds a new object of its own type", (
        "It hands itself over and promises to return its own exact type. "
        "No type hint can say both from inside a helper.")),
    "class_names": ("uses a name from the class body", (
        "Its decorator or default value is worked out while the class is "
        "being built, and only exists there.")),
}
FORCE = {  # reason -> what the forced edit is; anything not here needs a person
    "hands_self": "write cast(\"Class\", self) at each place, which only type checkers read",
    "swapped": "look the name up through the original file (core._ for _), so the tests' swap still reaches it",
    "private": "write the private name out in full, the way Python stores it (_Class__name)",
    "own_file": "read and set the value through the original file (core.x for x), and take core.__name__ for __name__",
}
