"""Reshape planned groups so they add no import cycle and hold no tiny module, before a plan is written."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from codeseams.planning.module_cycles import components, grouped, import_cycles

if TYPE_CHECKING:
    from codeseams.planning.plan import Definition

TINY_LINES = 10

Groups = list[list["Definition"]]


class PlanError(Exception):
    """A source layout cannot be represented within the requested plan bounds."""


def untangle(groups: Groups, definitions: Sequence[Definition], limit: int) -> Groups:
    """Return the groups with every new import cycle removed and modules under 10 lines folded into a neighbour.

    A cycle is merged into one module when it fits the line limit. Otherwise the fewest definitions that close it
    go back to the module holding most of their callers. When that cannot finish, the groups are laid out in
    dependency order instead, which can never hold a cycle.
    """
    graph = _Graph(definitions)
    state = [list(group) for group in groups if group]
    state = _break_cycles(state, graph, limit)
    return _fold_tiny(state, graph, limit)


class _Graph:
    """Hold the definitions with their callers and source order, so each step looks them up quickly."""

    def __init__(self, definitions: Sequence[Definition]) -> None:
        self.definitions = list(definitions)
        self.order = {item.identifier: index for index, item in enumerate(self.definitions)}
        self.callers: dict[str, list[str]] = {item.identifier: [] for item in self.definitions}
        for item in self.definitions:
            for use in sorted(item.uses):
                if use in self.callers and use != item.identifier:
                    self.callers[use].append(item.identifier)

    def new_cycles(self, groups: Groups) -> list[list[int]]:
        """Return the new import cycles between groups, as lists of group positions."""
        placements = {item.identifier: [f"{index:06d}"] for index, group in enumerate(groups) for item in group}
        new, _ = import_cycles(self.definitions, placements)
        return [[int(name) for name in cycle] for cycle in new]

    def sorted(self, items: list[Definition]) -> list[Definition]:
        """Return definitions in source order."""
        return sorted(items, key=lambda item: self.order[item.identifier])


def lines(group: list[Definition]) -> int:
    """Return the physical lines of a group's definitions."""
    return sum(item.lines for item in group)


def _break_cycles(groups: Groups, graph: _Graph, limit: int) -> Groups:
    """Merge or move definitions until no new cycle is left, or lay the groups out in dependency order."""
    for _ in range(2 * len(graph.definitions) + 10):
        found = graph.new_cycles(groups)
        if not found:
            return groups
        cycle = found[0]
        if sum(lines(groups[index]) for index in cycle) <= limit:
            groups = _merged(groups, cycle, graph)
            continue
        moved = _moved_back(groups, cycle, graph, limit)
        if moved is None:
            break
        groups = moved
    return _layered(groups, graph, limit)


def _merged(groups: Groups, members: list[int], graph: _Graph) -> Groups:
    """Return the groups with *members* joined at the place of the first one, in source order."""
    keep = min(members)
    joined = graph.sorted([item for index in members for item in groups[index]])
    return [joined if index == keep else group for index, group in enumerate(groups)
            if index == keep or index not in members]


def _moved_back(groups: Groups, cycle: list[int], graph: _Graph, limit: int) -> Groups | None:
    """Move the fewest definitions that close one link of the cycle to the module holding most of their callers.

    Each link a -> b exists because a uses some definitions of b. Moving those away from b removes the link.
    Returns None when no such move fits the line limit.
    """
    owner = {item.identifier: index for index, group in enumerate(groups) for item in group}
    by_id = {item.identifier: item for group in groups for item in group}
    choices = []
    for position, source in enumerate(cycle):
        target = cycle[(position + 1) % len(cycle)]
        used = sorted({use for item in groups[source] for use in item.uses if owner.get(use) == target},
                      key=graph.order.__getitem__)
        moving = [by_id[identifier] for identifier in used]
        home = _callers_home(used, target, source, owner, graph)
        if moving and lines(groups[home]) + lines(moving) <= limit:
            choices.append((len(moving), lines(moving), position, home, target, moving))
    if not choices:
        return None
    _, _, _, home, target, moving = min(choices, key=lambda choice: choice[:3])
    leaving = {item.identifier for item in moving}
    result = [list(group) for group in groups]
    result[target] = [item for item in result[target] if item.identifier not in leaving]
    result[home] = graph.sorted(result[home] + moving)
    return [group for group in result if group]


def _callers_home(used: list[str], target: int, source: int, owner: dict[str, int], graph: _Graph) -> int:
    """Return the group, other than *target*, holding most callers of the used definitions. Ties go to *source*."""
    counts: dict[int, int] = {}
    for identifier in used:
        for caller in graph.callers[identifier]:
            group = owner.get(caller)
            if group is not None and group != target:
                counts[group] = counts.get(group, 0) + 1
    return min(counts, key=lambda group: (-counts[group], group != source, group)) if counts else source


def _layered(groups: Groups, graph: _Graph, limit: int) -> Groups:
    """Lay definitions out in dependency order, cut into pieces that fit the limit, then rejoin what fits.

    Definitions that call each other in a loop stay together. Pieces only ever use earlier pieces, so the result
    has no cycle at all. One definition longer than the limit stands alone, since moving code cannot cut it.
    Raises PlanError when a loop of several definitions is larger than the limit.
    """
    owner = {item.identifier: index for index, group in enumerate(groups) for item in group}
    pieces: Groups = []
    for loop in _dependency_order(graph, owner):
        size = lines(loop)
        if size > limit and len(loop) > 1:
            names = ", ".join(item.identifier for item in loop[:3]) + (" and more" if len(loop) > 3 else "")
            raise PlanError(f"{len(loop)} definitions ({names}) use each other in a loop and have {size} lines "
                            f"together, more than max_module_lines of {limit}. Raise the limit or break the loop.")
        same = pieces and owner[pieces[-1][0].identifier] == owner[loop[0].identifier]
        if same and lines(pieces[-1]) + size <= limit:
            pieces[-1].extend(loop)
        else:
            pieces.append(list(loop))
    return _rejoined([graph.sorted(piece) for piece in pieces], graph, limit, owner)


def _dependency_order(graph: _Graph, owner: dict[str, int]) -> list[list[Definition]]:
    """Return loops of definitions so each one comes after everything it uses, keeping each group together."""
    edges = {item.identifier: sorted(use for use in item.uses if use in graph.order and use != item.identifier)
             for item in graph.definitions}
    loop_of = components(edges)
    loops: dict[int, list[Definition]] = {number: [] for number in grouped(loop_of)}
    for item in graph.definitions:
        loops[loop_of[item.identifier]].append(item)
    needs = {number: {loop_of[use] for item in loop for use in edges[item.identifier]} - {number}
             for number, loop in loops.items()}
    done: list[int] = []
    waiting = set(loops)
    while waiting:
        ready = [number for number in waiting if needs[number] <= set(done)]
        number = min(ready, key=lambda key: (owner[loops[key][0].identifier], graph.order[loops[key][0].identifier]))
        done.append(number)
        waiting.discard(number)
    return [loops[number] for number in done]


def _rejoined(pieces: Groups, graph: _Graph, limit: int, owner: dict[str, int]) -> Groups:
    """Join pieces that came from one group again whenever the join fits and adds no cycle."""
    index = 0
    while index < len(pieces):
        group = owner[pieces[index][0].identifier]
        joins = (_joined(pieces, index, other, graph, limit) for other in range(index + 1, len(pieces))
                 if owner[pieces[other][0].identifier] == group)
        joined = next((result for result in joins if result is not None), None)
        if joined is None:
            index += 1
        else:
            pieces = joined
    return pieces


def _joined(groups: Groups, first: int, second: int, graph: _Graph, limit: int) -> Groups | None:
    """Return the groups with two joined, or None when that breaks the limit or adds a cycle."""
    if lines(groups[first]) + lines(groups[second]) > limit:
        return None
    result = _merged(groups, [first, second], graph)
    return None if graph.new_cycles(result) else result


def _fold_tiny(groups: Groups, graph: _Graph, limit: int) -> Groups:
    """Fold each module under 10 lines into its closest related module, when the fold fits and adds no cycle."""
    tried: set[frozenset[str]] = set()
    while True:
        small = [index for index, group in enumerate(groups) if lines(group) < TINY_LINES and _key(group) not in tried]
        if not small:
            return groups
        index = min(small, key=lambda position: (lines(groups[position]), position))
        tried.add(_key(groups[index]))
        for other in _closest(groups, index):
            folded = _joined(groups, index, other, graph, limit)
            if folded is not None:
                groups = folded
                break


def _key(group: list[Definition]) -> frozenset[str]:
    """Return the members of a group as a set, to remember which groups were tried."""
    return frozenset(item.identifier for item in group)


def _closest(groups: Groups, index: int) -> list[int]:
    """Return the related groups, closest first.

    Closeness is the number of uses between the two groups, then sharing a source file, then sharing a folder.
    Groups that share none of these are not related. Among equals a module of 10 lines or more comes first, then
    the smaller one.
    """
    mine = {item.identifier for item in groups[index]}
    files = {item.path for item in groups[index]}
    folders = {item.path.rpartition("/")[0] for item in groups[index]}
    ranked = []
    for other, group in enumerate(groups):
        if other == index:
            continue
        theirs = {item.identifier for item in group}
        links = sum(len(item.uses & mine) for item in group) + sum(len(item.uses & theirs) for item in groups[index])
        shared_file = any(item.path in files for item in group)
        shared_folder = any(item.path.rpartition("/")[0] in folders for item in group)
        if links or shared_file or shared_folder:
            ranked.append((-links, not shared_file, not shared_folder, lines(group) < TINY_LINES, lines(group), other))
    return [entry[-1] for entry in sorted(ranked)]
