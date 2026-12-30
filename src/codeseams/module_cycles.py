"""Find import cycles between planned modules, and the graph searches that find them."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from typing import Any, Protocol


class Uses(Protocol):
    """A definition with a file and the definitions it uses."""

    identifier: str
    path: str
    uses: frozenset[str]


def import_cycles(
    definitions: Sequence[Uses], placements: dict[str, list[str]],
) -> tuple[list[list[str]], list[list[str]]]:
    """Return new and existing import cycles between plan modules.

    An import between two modules is old when the two definitions behind it sit in files that are already tied
    together in an import cycle of the code. A module cycle is new when it needs at least one import that is not
    old. Each cycle is the ordered list of module names, starting at the alphabetically first one.
    """
    edges = _module_edges(definitions, placements, _cyclic_files(definitions))
    graph = _adjacency(edges)
    component = components(graph)
    new = {rotate(close(source, target, graph, component))
           for (source, target), old in edges.items() if not old and component[source] == component[target]}
    existing = set()
    for members in grouped(component).values():
        inside = [(source, target) for (source, target) in edges if source in members and target in members]
        if len(members) > 1 and all(edges[edge] for edge in inside):
            source, target = min(inside)
            existing.add(rotate(close(source, target, graph, component)))
    return [list(cycle) for cycle in sorted(new)], [list(cycle) for cycle in sorted(existing)]


def _cyclic_files(definitions: Sequence[Uses]) -> dict[str, int]:
    """Map each file that sits in an import cycle of the code to its cycle group."""
    path_of = {item.identifier: item.path for item in definitions}
    graph: dict[str, set[str]] = {item.path: set() for item in definitions}
    for item in definitions:
        graph[item.path].update(path_of[use] for use in item.uses if use in path_of and path_of[use] != item.path)
    component = components(graph)
    groups = grouped(component)
    return {path: number for path, number in component.items() if len(groups[number]) > 1}


def _module_edges(
    definitions: Sequence[Uses], placements: dict[str, list[str]], cyclic: dict[str, int],
) -> dict[tuple[str, str], bool]:
    """Map each import between two modules to whether the code already had it inside a cycle."""
    path_of = {item.identifier: item.path for item in definitions}
    edges: dict[tuple[str, str], bool] = {}
    for item in definitions:
        for use in item.uses & placements.keys():
            old = item.path in cyclic and cyclic[item.path] == cyclic.get(path_of.get(use, ""))
            for source in set(placements.get(item.identifier, ())):
                for target in set(placements[use]) - {source}:
                    edges[(source, target)] = edges.get((source, target), False) or old
    return edges


def _adjacency(edges: dict[tuple[str, str], bool]) -> dict[str, list[str]]:
    """Return sorted neighbour lists so every search is repeatable."""
    graph: dict[str, set[str]] = {}
    for source, target in edges:
        graph.setdefault(source, set()).add(target)
        graph.setdefault(target, set())
    return {node: sorted(targets) for node, targets in sorted(graph.items())}


def components(graph: dict[str, Any]) -> dict[str, int]:
    """Number the strongly connected components of a graph, without recursion."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    component: dict[str, int] = {}
    for start in sorted(graph):
        if start not in index:
            _strong_connect(start, graph, index, low, stack, on_stack, component)
    return component


def _strong_connect(
    start: str, graph: dict[str, Any], index: dict[str, int], low: dict[str, int],
    stack: list[str], on_stack: set[str], component: dict[str, int],
) -> None:
    """Run Tarjan's algorithm from one node with an explicit work stack."""
    work = [(start, iter(sorted(graph[start])))]
    index[start] = low[start] = len(index)
    stack.append(start)
    on_stack.add(start)
    while work:
        node, targets = work[-1]
        target = next(targets, None)
        if target is None:
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                _pop_component(node, stack, on_stack, component)
        elif target not in index:
            index[target] = low[target] = len(index)
            stack.append(target)
            on_stack.add(target)
            work.append((target, iter(sorted(graph[target]))))
        elif target in on_stack:
            low[node] = min(low[node], index[target])


def _pop_component(root: str, stack: list[str], on_stack: set[str], component: dict[str, int]) -> None:
    """Give every node above *root* on the stack the same component number, taken from the root."""
    number = len(component)
    while True:
        node = stack.pop()
        on_stack.discard(node)
        component[node] = number
        if node == root:
            return


def grouped(component: dict[str, int]) -> dict[int, set[str]]:
    """Group nodes by component number."""
    groups: dict[int, set[str]] = {}
    for node, number in component.items():
        groups.setdefault(number, set()).add(node)
    return groups


def close(source: str, target: str, graph: dict[str, list[str]], component: dict[str, int]) -> list[str]:
    """Return the shortest cycle through the edge source -> target, inside one component."""
    previous = {target: target}
    queue = deque([target])
    while queue and source not in previous:
        node = queue.popleft()
        for neighbour in graph[node]:
            if neighbour not in previous and component[neighbour] == component[source]:
                previous[neighbour] = node
                queue.append(neighbour)
    path = [source]
    while path[-1] != target:
        path.append(previous[path[-1]])
    return [source, *reversed(path[1:])]


def rotate(cycle: list[str]) -> tuple[str, ...]:
    """Start a cycle at its alphabetically first module, so output is stable."""
    start = cycle.index(min(cycle))
    return tuple(cycle[start:] + cycle[:start])
