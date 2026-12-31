"""Pick the model each call group uses, and count each group's calls apart so a run says which model served which."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from codeseams.model_rules import cost_cap, model_names
from codeseams.model_rules.key_guard import mask_config
from codeseams.model_rules.prices import price_for
from codeseams.model_rules.usage import BusyClock, Counted, Usage
from codeseams.models import Model, ModelError

# Every model call belongs to one group. Plan covers planning, module naming, question writing and untangle
# proposals. Guess covers the calls that pick the file a newcomer would open.
GROUPS = ("plan", "guess")
LOG = logging.getLogger("codeseams")
FOUND_LOCALLY = "Using {label}, found on this machine since no model is set in [tool.seams.model]."


def group_configs(
    settings: Any, find: Callable[[], Any], say: Callable[[str], None],
) -> dict[str, dict[str, Any]] | None:
    """Return the plan and guess model tables, or None when no model is set and none runs on this machine.

    Any model table counts as set, and then nothing is probed. With none, both groups use the model a local
    server offers, and *say* hears which one.
    """
    if settings.get("model") is not None:
        return {group: dict(settings.model_for(group)) for group in GROUPS}
    found = find()
    if found is None:
        return None
    say(FOUND_LOCALLY.format(label=found.label))
    return {group: dict(found.config) for group in GROUPS}


class CallGroups:
    """The models of one run by group, each loaded once and counted apart."""

    def __init__(self, configs: Mapping[str, Mapping[str, Any]] | None, load: Callable[[dict], Model],
                 prices: Mapping[str, Any] | None = None, workers: int = 1) -> None:
        self.configs = {group: dict(table) for group, table in (configs or {}).items() if table}
        self._load, self._prices, self._workers = load, prices, workers
        self._clock = BusyClock()  # shared, so plan and guess calls running at once count their time once
        self._models: dict[str, Counted] = {}
        self._earlier: dict[str, dict[str, Any]] = {}
        self._digests: dict[str, str | None] = {}
        self._refuse_unpriced()

    def _refuse_unpriced(self) -> None:
        """Under a --max-cost cap, refuse before any call when a group's model has no known price."""
        if cost_cap.active() is None:
            return
        for table in self.configs.values():
            if price_for(table, self._prices) is None:
                raise cost_cap.CostCapUnpriced(model_names.label(table))

    def has(self, group: str) -> bool:
        """Say whether the group has a model."""
        return group in self.configs

    def model(self, group: str) -> Counted:
        """Return the group's model, counted. A provider that cannot be built raises ModelError or ValueError."""
        if group not in self._models:
            LOG.debug("The %s model table is %s", group, mask_config(self.configs[group]))
            price = price_for(self.configs[group], self._prices)
            loaded = self._load(dict(self.configs[group]))
            self._models[group] = Counted(loaded, Usage(), price, self._clock, workers_for(loaded, self._workers))
            self._models[group].label = model_names.label(self.configs[group])
        return self._models[group]

    def total(self) -> Usage:
        """Add up the calls of every group."""
        total = Usage()
        for model in self._models.values():
            total.merge(model.usage)
        return total

    def made_earlier(self, step: str, item: dict[str, Any], source: str) -> None:
        """Record the model an earlier run used for *step*, such as the one that wrote saved questions."""
        self._earlier[step] = {**item, "step": step, "saved_in": source}

    def entries(self) -> list[dict[str, Any]]:
        """Name the model of each step, by provider and model only. A step called this run carries its usage.

        A step this run took from an earlier run's saved result names the model recorded there, never the one
        configured now.
        """
        found = []
        for group in GROUPS:
            if group in self._models:
                found.append({**self.entry(group), "usage": self._models[group].usage.as_json()})
            earlier = self._earlier.get(group)
            if earlier and not (found and _same(found[-1], earlier)):
                found.append(earlier)
        return found

    def entry(self, group: str) -> dict[str, str]:
        """Name the group's configured model by provider and model only."""
        loaded = self._models.get(group)
        return model_names.entry(group, self.configs[group], loaded.name if loaded else model_names.UNKNOWN)

    def digest(self, group: str) -> str | None:
        """Return the digest the group's provider reports for its model, such as Ollama's, or None.

        A provider reports one through an optional digest() method. A model that cannot be built, or a server that
        does not answer, gives None, so asking never stops a run.
        """
        if group not in self._digests:
            self._digests[group] = None
            try:
                report = getattr(self.model(group).model, "digest", None)
                found = report() if callable(report) else None
            except (ModelError, ValueError, OSError) as error:
                LOG.debug("The %s model reports no digest: %s", group, error)
                found = None
            self._digests[group] = found.strip() if isinstance(found, str) and found.strip() else None
        return self._digests[group]

    def identities(self) -> list[dict[str, Any]]:
        """Name the model set for each step with its digest when the provider reports one. Nothing is called."""
        return [self._with_digest(self.entry(group)) for group in GROUPS if group in self.configs]

    def with_digests(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add the digest to each entry this run's models made. Entries from an earlier run stay as saved."""
        return [entry if "saved_in" in entry else self._with_digest(entry) for entry in entries]

    def _with_digest(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Return *entry* with a digest field when its step's provider reports one."""
        found = self.digest(entry["step"]) if entry["step"] in self.configs else None
        return {**entry, "digest": found} if found else entry

    def as_json(self) -> dict[str, Any]:
        """Return the usage and models fields a JSON report carries."""
        return {"usage": self.total().as_json(), "models": self.entries()}

    def model_seconds(self) -> float:
        """Return the wall time some provider call was open, failed requests included, each moment once."""
        return self._clock.seconds

    def lines(self) -> list[str]:
        """Say the run's calls in total and per step, then one Model line per step, in sentences with no colon."""
        total = self.total()
        lines = [f"This run made {total.words()}."]
        entries = self.entries()
        for entry in entries:
            if entry["step"] in self._models:
                usage = self._models[entry["step"]].usage
                lines.append(f"The {entry['step']} model served {usage.words()}.")
        return lines + model_names.lines(entries)


def workers_for(model: Model, workers: int) -> int:
    """Return how many calls the model may take at once. A provider that does not say concurrent_calls gets one."""
    return max(1, workers) if getattr(model, "concurrent_calls", False) is True else 1


def _same(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Say whether two entries name the same model for the same step."""
    return all(first.get(key) == second.get(key) for key in ("provider", "name", "step"))

