"""Load Seams settings from project files."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codeseams.model_rules.model_keys import check_file_keys, check_preset_keys
from codeseams.model_rules.model_settings import check_model_tables, endpoint_keys_to_set, merge
from codeseams.model_rules.prices import check_prices
from codeseams.model_rules.spend import check_limits

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - used only on Python 3.10
    import tomli as tomllib


MAX_MODEL_WORKERS = 32  # more calls at once than this only queues them at the model server
DEFAULT_VALUES: dict[str, Any] = {
    "exclude": [],
    "include_tests": False,
    "max_complexity": 15,
    "max_file_lines": 1000,
    "max_function_lines": 40,
    "max_helpers_inline": 5,
    "max_module_lines": 1500,
    "model_workers": 4,
    "package_min_lines": 50,
    "purpose_lines": True,
    "runtime_imports_checked": [],
}


class SettingsError(Exception):
    """A project settings file cannot be used."""


@dataclass(frozen=True)
class Settings:
    """The effective settings and the file that supplied them."""

    values: Mapping[str, Any]
    source: Path | None = None

    def get(self, name: str, default: Any = None) -> Any:
        """Return a setting value."""
        return self.values.get(name, default)

    def model_for(self, group: str = "base") -> Mapping[str, Any]:
        """Return the base, plan, or guess model configuration with fallback."""
        model = self.values.get("model", {})
        if not isinstance(model, Mapping):
            return {}
        if group == "base":
            return {key: value for key, value in model.items() if key not in {"plan", "guess"}}
        override = model.get(group, {})
        if not isinstance(override, Mapping):
            return {}
        base = {key: value for key, value in model.items() if key not in {"plan", "guess"}}
        _refuse_inherited_endpoint(base, override, f"[{model_table(self.source)}.{group}]")
        return merge(base, override)


def model_table(source: Path | None) -> str:
    """Name the base model table as the settings file spells it."""
    return "model" if source is not None and source.name == "seams.toml" else "tool.seams.model"


def _refuse_inherited_endpoint(base: Mapping[str, Any], override: Mapping[str, Any], table: str) -> None:
    """Refuse a group table that changes provider but would send its calls to the base table's address or key."""
    missing = endpoint_keys_to_set(base, override)
    if missing:
        raise SettingsError(f"{table} changes provider and must set {', '.join(missing)}")


def load_settings(directory: Path | str | None = None) -> Settings:
    """Load pyproject settings first, then a standalone Seams file."""
    root = Path.cwd() if directory is None else Path(directory)
    pyproject = root / "pyproject.toml"
    standalone = root / "seams.toml"

    configured = _pyproject_seams(_read_toml(pyproject), pyproject) if pyproject.is_file() else None
    other = _read_toml(standalone) if standalone.is_file() else None
    with _as_settings_error():  # Keys are refused in both files, even the one Seams then ignores.
        for document, path in ((configured, pyproject), (other, standalone)):
            if document is not None:
                check_file_keys(document, path)
    if configured is not None and other is not None and "model" in configured and "model" in other:
        raise SettingsError(f"Both {pyproject} and {standalone} set a model. Keep the model tables in one of "
                            "them.")
    chosen, source = (configured, pyproject) if configured is not None else (other, standalone)
    if chosen is None:
        chosen, source = {}, None
    if "model" not in chosen and (mine := _own_model()) is not None:
        chosen = {**chosen, "model": mine[0]}
        source = source or mine[1]
    return _settings(chosen, source)


def own_settings_path() -> Path:
    """Return the developer's own settings file, for a model set once and used in every project that sets none."""
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if os.name == "nt" else "")
    return (Path(base) if base else Path.home() / ".config") / "seams" / "seams.toml"


def _own_model() -> tuple[Mapping[str, Any], Path] | None:
    """Return the model tables of the developer's own file. Its other settings belong to a project, so they are refused."""
    path = own_settings_path()
    try:
        found = path.is_file()
    except (OSError, RuntimeError):
        return None
    if not found:
        return None
    document = _read_toml(path)
    with _as_settings_error():
        check_file_keys(document, path)
    extra = sorted(set(document) - {"model"})
    if extra:
        raise SettingsError(f"{path} holds only the [model] tables. Move {', '.join(extra)} to the project's own settings.")
    model = document.get("model")
    return (model, path) if model is not None else None


def _read_toml(path: Path) -> Mapping[str, Any]:
    try:
        with path.open("rb") as settings_file:
            document = tomllib.load(settings_file)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SettingsError(f"Could not read settings file {path}: {error}") from error
    if not isinstance(document, Mapping):
        raise SettingsError(f"Settings file {path} must contain a TOML table.")
    return document


def _pyproject_seams(document: Mapping[str, Any], path: Path) -> Mapping[str, Any] | None:
    tool = document.get("tool")
    if tool is None:
        return None
    if not isinstance(tool, Mapping):
        raise SettingsError(f"Settings file {path} has a [tool] value that is not a table.")
    seams = tool.get("seams")
    if seams is None:
        return None
    if not isinstance(seams, Mapping):
        raise SettingsError(f"Settings file {path} has a [tool.seams] value that is not a table.")
    return seams


def _settings(configured: Mapping[str, Any], source: Path | None) -> Settings:
    values = dict(DEFAULT_VALUES)
    values.update(configured)
    providers = _providers(configured, source)
    if providers:
        values["providers"] = providers
    if "model" in values:
        values["model"] = _expand_presets(values["model"], providers)
    _validate_structure_settings(values)
    _validate_model_settings(values, source)
    if "prices" in values:
        with _as_settings_error():
            check_prices(values["prices"], "prices" if source is not None and source.name == "seams.toml"
                         else "tool.seams.prices")
    if "limits" in values:
        with _as_settings_error():
            check_limits(values["limits"], "limits" if source is not None and source.name == "seams.toml"
                         else "tool.seams.limits")
    return Settings(values=values, source=source)


def _providers(configured: Mapping[str, Any], source: Path | None) -> dict[str, Mapping[str, Any]]:
    """Read user presets first, then let project presets with the same name win."""
    user_path = Path.home() / ".config" / "seams" / "providers.toml"
    user = _read_toml(user_path).get("providers", {}) if user_path.is_file() else {}
    project = configured.get("providers", {})
    if not isinstance(user, Mapping) or not isinstance(project, Mapping):
        raise SettingsError("[providers] must be a table")
    with _as_settings_error():
        check_preset_keys(user, "providers", user_path)
    combined = {**user, **project}
    result: dict[str, Mapping[str, Any]] = {}
    for name, preset in combined.items():
        if not isinstance(name, str) or not isinstance(preset, Mapping):
            raise SettingsError(f"[providers.{name}] must be a table")
        provider_type = preset.get("type")
        if not isinstance(provider_type, str):
            raise SettingsError(f"[providers.{name}] type must name a built-in provider")
        result[name] = {key: value for key, value in preset.items() if key != "type"} | {"provider": provider_type}
    return result


def _expand_presets(model: Any, presets: Mapping[str, Mapping[str, Any]]) -> Any:
    """Replace a preset provider name with its built-in provider settings."""
    if not isinstance(model, Mapping):
        return model

    def expand(table: Any) -> Any:
        if not isinstance(table, Mapping):
            return table
        name = table.get("provider")
        if name not in presets:
            return table
        preset = presets[name]
        overrides = {key: value for key, value in table.items() if key != "provider"}
        return {**preset, **overrides}

    return {**expand(model), **{group: expand(model[group]) for group in ("plan", "guess") if group in model}}


def _validate_structure_settings(values: Mapping[str, Any]) -> None:
    """Reject malformed structure-fact settings before scanning files."""
    for key in ("max_file_lines", "max_complexity", "max_function_lines"):
        value = values.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SettingsError(f"[tool.seams] {key} must be a non-negative integer")
    module_lines = values.get("max_module_lines")
    if isinstance(module_lines, bool) or not isinstance(module_lines, int) or module_lines < 1:
        raise SettingsError("[tool.seams] max_module_lines must be a positive integer")
    workers = values.get("model_workers")
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= MAX_MODEL_WORKERS:
        raise SettingsError(f"[tool.seams] model_workers must be a whole number from 1 to {MAX_MODEL_WORKERS}")
    for key in ("include_tests", "purpose_lines"):
        if not isinstance(values.get(key), bool):
            raise SettingsError(f"[tool.seams] {key} must be true or false")
    exclude = values.get("exclude")
    if not isinstance(exclude, list) or not all(isinstance(item, str) for item in exclude):
        raise SettingsError("[tool.seams] exclude must be a list of strings")
    checked = values.get("runtime_imports_checked")
    if not isinstance(checked, list) or not all(isinstance(item, str) for item in checked):
        raise SettingsError("[tool.seams] runtime_imports_checked must be a list of file paths")
    _validate_plan_settings(values.get("plan", {}))


def _validate_plan_settings(plan: Any) -> None:
    """Reject a [tool.seams.plan] table whose vague_names is not a list of strings."""
    if not isinstance(plan, Mapping):
        raise SettingsError("[tool.seams.plan] must be a table")
    names = plan.get("vague_names", [])
    if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
        raise SettingsError("[tool.seams.plan] vague_names must be a list of strings")


def _validate_model_settings(values: Mapping[str, Any], source: Path | None) -> None:
    """Check the model tables as each group will use them, after the key rules have passed."""
    model = values.get("model")
    if model is None:
        return
    prefix = model_table(source)
    if not isinstance(model, Mapping):
        raise SettingsError(f"[{prefix}] must be a table")
    for group in ("plan", "guess"):
        if group in model and not isinstance(model[group], Mapping):
            raise SettingsError(f"[{prefix}.{group}] must be a table")
    with _as_settings_error():
        check_model_tables(model, prefix)


@contextmanager
def _as_settings_error() -> Iterator[None]:
    """Report a broken model table as a settings error, which exits 2."""
    try:
        yield
    except ValueError as error:
        raise SettingsError(str(error)) from error
