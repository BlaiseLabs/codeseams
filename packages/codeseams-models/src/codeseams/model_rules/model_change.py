"""Decide whether a check may compare with a baseline made by another model, and say why in one sentence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from codeseams.model_rules.model_names import STEPS, UNKNOWN, safe_name

FLAG = "--allow-model-change"
_DIGEST_SHOWN = 12


@dataclass(frozen=True)
class Gate:
    """What a check does about the models. *status* is same, refused, allowed or no_model."""

    status: str
    sentence: str = ""
    baseline: list[dict[str, str]] = field(default_factory=list)
    current: list[dict[str, str]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        """Return the model_change field a JSON or MCP result carries."""
        return {"status": self.status, "sentence": self.sentence, "baseline": self.baseline, "current": self.current}


def gate(saved: Mapping[str, Any], current: list[Mapping[str, Any]] | None, allow: bool) -> Gate:
    """Compare the baseline's models with the ones set now, one step at a time.

    *current* is None when no model is set, and then only structure problems are compared, so nothing is refused.
    The same goes for a baseline that says no model made it, since it holds no score to compare. A step the baseline
    did not record counts as a different model.
    """
    if current is None or _nothing_recorded(saved):
        return Gate("no_model")
    baseline = [_saved(saved, step) for step in STEPS]
    now = [_pick(current, step) for step in STEPS]
    if all(same(old, new) for old, new in zip(baseline, now)):
        return Gate("same", baseline=baseline, current=now)
    was, uses = describe(baseline), describe(now)
    if allow:
        return Gate("allowed", f"The scores come from different models. The baseline was made with {was} and this "
                               f"check uses {uses}.", baseline, now)
    return Gate("refused", f"Seams will not compare with the baseline in .seams/baseline.json because it was made "
                           f"with {was} and this check uses {uses}, so run seams baseline again or pass {FLAG}.",
                baseline, now)


def same(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Say whether two entries name one model. Provider, name with its tag, and digest must all match.

    An unknown model is never the same as any other. A digest counts only when both sides have one. An Ollama
    name with no tag means the tag latest.
    """
    if UNKNOWN in (first["provider"], first["name"], second["provider"], second["name"]):
        return False
    if first["provider"] != second["provider"] or _name(first) != _name(second):
        return False
    return not (first.get("digest") and second.get("digest") and first["digest"] != second["digest"])


def label(entry: Mapping[str, Any]) -> str:
    """Write one model as provider/name, with the start of its digest after @ when it has one."""
    if entry["provider"] == UNKNOWN and entry["name"] == UNKNOWN:
        return "a model it did not record"
    digest = str(entry.get("digest") or "").removeprefix("sha256:")
    return f"{entry['provider']}/{entry['name']}" + (f"@{digest[:_DIGEST_SHOWN]}" if digest else "")


def describe(entries: list[Mapping[str, Any]]) -> str:
    """Say the models of all steps, once when every step used the same one, such as ollama/gemma3:4b."""
    labels = [label(entry) for entry in entries]
    if len(set(labels)) == 1:
        return labels[0]
    return " and ".join(f"{text} for {entry['step']}" for text, entry in zip(labels, entries))


def _name(entry: Mapping[str, Any]) -> str:
    """Return the name as compared. Ollama names gain the tag latest when they have none."""
    if entry["provider"] != "ollama":
        return str(entry["name"])
    from codeseams.models.ollama import with_tag

    return with_tag(str(entry["name"]))


def _nothing_recorded(saved: Mapping[str, Any]) -> bool:
    """Say whether the baseline says no model made it, with an empty models list."""
    return saved.get("models") == []


def _saved(saved: Mapping[str, Any], step: str) -> dict[str, str]:
    """Return the baseline's entry for *step* with its digest, or an unknown one."""
    models = saved.get("models")
    return _pick(models if isinstance(models, list) else [], step)


def _pick(models: list[Any], step: str) -> dict[str, str]:
    """Find the first entry for *step* that names a provider and a model, keeping only identity fields."""
    for item in models:
        if isinstance(item, Mapping) and item.get("step") == step and _named(item):
            found = {"provider": safe_name(item["provider"]), "name": safe_name(item["name"]), "step": step}
            if isinstance(item.get("digest"), str) and item["digest"].strip():
                found["digest"] = item["digest"].strip()
            return found
    return {"provider": UNKNOWN, "name": UNKNOWN, "step": step}


def _named(item: Mapping[str, Any]) -> bool:
    """Say whether an entry has a non-empty provider and name."""
    return all(isinstance(item.get(key), str) and item[key].strip() for key in ("provider", "name"))
