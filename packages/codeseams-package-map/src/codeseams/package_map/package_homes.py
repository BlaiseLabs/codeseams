"""Find the Python packages inside a project, both uv workspace members and those the main package carries with it."""

from __future__ import annotations

from pathlib import Path

from codeseams.package_map.workspace_toml import WorkspaceError, normalize, read


def bundled_folders(root: Path, data: dict) -> list[Path]:
    """Return the packages the main one ships, going by the folders its hatch wheel settings list."""
    listed = data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {}).get("packages", [])
    found = []
    for item in listed if isinstance(listed, list) else []:
        folder = root / str(item)
        while folder != root and root in folder.parents:
            folder = folder.parent
            if folder != root and (folder / "pyproject.toml").is_file():
                found.append(folder)
                break
    return sorted(set(found))


def package_homes(root: Path) -> dict[str, str]:
    """Map the folder of each package the main one carries to the package's name. A file that cannot be read gives none."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return {}
    try:
        folders = bundled_folders(root, read(path.read_text(encoding="utf-8")))
        return {folder.relative_to(root).as_posix(): normalize(str(read((folder / "pyproject.toml").read_text(encoding="utf-8"))
                                                                   .get("project", {}).get("name") or folder.name)) for folder in folders}
    except (OSError, UnicodeDecodeError, WorkspaceError):  # the commands that need this file read it again and say what is wrong with it
        return {}
