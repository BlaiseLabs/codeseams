"""Unit checks for every reason a class method cannot move unchanged."""

from __future__ import annotations

import ast

from codeseams.split.blockers import group_methods, reasons


def _reasons(method: str, *, patched: dict[str, list[str]] | None = None, again: set[str] | None = None) -> dict[str, int]:
    """Return the splitter reasons for one method in a deliberately small class."""
    tree = ast.parse(
        """\
class Base:
    pass
class Thing(Base):
    flag = 1
    __field = 2
    def __len__(self): return 1
    def swapped(self): return value
    def hands_self(self): return sink(self)
    def supered(self): return super().value()
    def private(self): return self.__field
    def own_file(self):
        global value
        return value
    def private_global(self): return __module_secret
    def globals_call(self): return globals()
    def name_taken(self, core):
        global value
        return value
    def own_type(self) -> Self: return sink(self)
    def class_names(self, value=flag): return value
"""
    )
    cls = tree.body[1]
    return reasons(
        group_methods(cls)[method],
        cls,
        patched or {},
        {"Base", "Thing"},
        "core",
        again or set(),
    )


def test_special_method_is_kept_with_the_class() -> None:
    """Dunder methods are core class behaviour."""
    assert "special" in _reasons("__len__")


def test_test_swapped_name_blocks_a_move() -> None:
    """A helper would otherwise read a test replacement from the wrong module."""
    assert "swapped" in _reasons("swapped", patched={"value": ["test_core.py:1"]})


def test_handing_self_to_other_code_blocks_a_move() -> None:
    """A helper changes the static type of a bare self argument."""
    assert "hands_self" in _reasons("hands_self")


def test_zero_argument_super_blocks_a_move() -> None:
    """Zero-argument super depends on the class containing the method."""
    assert "super" in _reasons("supered")


def test_private_attribute_blocks_a_move() -> None:
    """Double-underscore attributes are mangled using their containing class."""
    assert "private" in _reasons("private")


def test_global_value_blocks_a_move() -> None:
    """A global statement identifies the module whose value is read."""
    assert "own_file" in _reasons("own_file")


def test_private_module_name_blocks_a_move() -> None:
    """A private module global is mangled differently inside a helper."""
    assert "private_global" in _reasons("private_global")


def test_globals_call_blocks_a_move() -> None:
    """globals() would expose the helper module rather than the original one."""
    assert "globals_call" in _reasons("globals_call")


def test_original_module_name_collision_blocks_forcing() -> None:
    """A local called core prevents forced core.value rewrites."""
    assert "name_taken" in _reasons("name_taken")


def test_exact_self_return_type_blocks_a_move() -> None:
    """A bare self passed elsewhere cannot retain an exact Self promise."""
    assert "own_type" in _reasons("own_type")


def test_class_body_default_blocks_a_move() -> None:
    """Defaults are evaluated in the class body, not in the helper."""
    assert "class_names" in _reasons("class_names")
