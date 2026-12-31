"""Remove dependency loops between planned shared modules."""
from __future__ import annotations

from codeseams.split.shared_choose import SharedState


def break_group_loops(state: SharedState) -> None:
    """Merge planned modules until their imports form no loop."""
    while True:
        edges = group_edges(state)
        loop = find_loop(edges)
        if not loop:
            break
        merge_loop_pair(state, loop[0], loop[1])
    state.mods = [module for module in state.mods if module["names"]]
    state.order = topo([module["module"] for module in state.mods], group_edges(state))


def group_edges(state: SharedState) -> set[tuple[str, str]]:
    """Return inter-module dependency edges for the planned definitions."""
    return {
        (state.group[name], state.group[dependency])
        for name in state.move for dependency in state.deps[name]
        if state.group[name] != state.group[dependency]
    }


def merge_loop_pair(state: SharedState, first: str, second: str) -> None:
    """Merge the second module in a detected loop into the first."""
    state.notes.append(f"{first} and {second} needed each other; merged into {first}")
    for name in state.move:
        if state.group[name] == second:
            state.group[name] = first
    kept = next(module for module in state.mods if module["module"] == first)
    removed = next(module for module in state.mods if module["module"] == second)
    kept["names"] += removed["names"]
    state.mods.remove(removed)


def find_loop(edges: set[tuple[str, str]]) -> list[str] | None:
    """Find one directed cycle in the module dependency graph."""
    graph = {}
    for left, right in edges:
        graph.setdefault(left, set()).add(right)
    seen, stack = set(), []
    for node in sorted(graph):
        found = visit(node, graph, seen, stack)
        if found:
            return found
    return None


def visit(node: str, graph: dict, seen: set, stack: list[str]) -> list[str] | None:
    """Depth-first search for a cycle rooted below one node."""
    if node in stack:
        return stack[stack.index(node):]
    if node in seen:
        return None
    seen.add(node)
    stack.append(node)
    for child in sorted(graph.get(node, ())):
        found = visit(child, graph, seen, stack)
        if found:
            return found
    stack.pop()
    return None


def topo(nodes: list[str], edges: set[tuple[str, str]]) -> list[str]:
    """Order modules with their dependencies before their users."""
    out, left = [], list(nodes)
    while left:
        free = [node for node in left if not any(a == node and b in left for a, b in edges)]
        if not free:
            return out + left
        out += free
        left = [node for node in left if node not in free]
    return out
