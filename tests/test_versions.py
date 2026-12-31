"""Test that every place that states the Seams version states the same one."""

from __future__ import annotations

import json
import re
from pathlib import Path

from codeseams import __version__

ROOT = Path(__file__).parents[1]


def test_every_package_states_the_same_version() -> None:
    project = re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.MULTILINE)
    assert project and project[1] == __version__
    manifests = [ROOT / "js/package.json", ROOT / "npm/package.json", *(ROOT / "npm/platforms").glob("*/package.json")]
    assert len(manifests) == 6
    for path in manifests:
        assert json.loads(path.read_text(encoding="utf-8"))["version"] == __version__, path
    platforms = json.loads((ROOT / "npm/package.json").read_text(encoding="utf-8"))["optionalDependencies"]
    assert set(platforms.values()) == {__version__}
