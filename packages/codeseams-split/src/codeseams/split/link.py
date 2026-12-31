"""Turn a link to a git repository into a folder on this machine.

Cloning only copies files, and nothing in them is run.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from codeseams.split.reasons import SplitRefused

_WEB = re.compile(r"^(?:https://)?(?P<host>[\w-]+(?:\.[\w-]+)+)/(?P<path>[^?#]+)")
_SSH = re.compile(r"^(?:ssh://)?git@(?P<host>[\w.-]+)[:/](?P<path>[^?#]+)$")
_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")
_STARTS = ("https://", "ssh://", "git@")
_PLAIN = re.compile(r"^[\w.][\w./-]*$")  # nothing git could read as an option


@dataclass(frozen=True)
class Link:
    """Where to clone from, which branch, and the file the link pointed at, when it named one."""

    url: str
    name: str
    branch: str = ""
    file: str = ""


def read_link(text: str) -> Link | None:
    """Read a repository link, or return None when the text is a path. A link to one file on GitHub names that file too."""
    found = _SSH.match(text) or _WEB.match(text)
    if not found:
        if "://" in text:
            raise SplitRefused("Seams clones from https and ssh links only. Leave any name or password out of the link, "
                               "git signs in the way it always does")
        return None
    written = text.startswith(_STARTS)
    if not written and found["host"] not in _HOSTS:
        return None  # a path such as lib.old/store.ts looks like an address without https://
    parts = found["path"].removesuffix("/").split("/")
    if len(parts) < 2 or not all(_PLAIN.match(part) and part != ".." for part in parts):
        raise SplitRefused("That link doesn't name a repository. It should look like https://github.com/owner/project")
    if found["host"] == "github.com":
        return _github(parts, "git@" in text)
    # Other hosts nest groups, so the whole path is the repository.
    return Link(text if written else f"https://{text}", parts[-1].removesuffix(".git"))


def _github(parts: list[str], ssh: bool) -> Link:
    """Read owner/project, then tree/BRANCH or blob/BRANCH/FILE when the link goes deeper."""
    owner, name = parts[0], parts[1].removesuffix(".git")
    url = f"git@github.com:{owner}/{name}.git" if ssh else f"https://github.com/{owner}/{name}.git"
    kind, rest = (parts[2], parts[3:]) if len(parts) > 3 else ("", [])
    if kind == "blob":
        return Link(url, name, rest[0], "/".join(rest[1:]))
    return Link(url, name, "/".join(rest) if kind == "tree" else "")


def fetch(link: Link, into: Path) -> tuple[Path, bool]:
    """Clone the link into a folder named after it and say whether it is new. A copy already there is used as it is."""
    folder = into / link.name
    if folder.exists():
        if _origin(folder) != _place(link.url):
            raise SplitRefused(f"There is already something else in {link.name} here. Run this from another folder")
        return _own_records(folder), False
    branch = ["--branch", link.branch] if link.branch else []
    ran = subprocess.run(["git", "clone", "--quiet", *branch, "--", link.url, str(folder)], capture_output=True,
                         encoding="utf-8", errors="replace", check=False)
    if ran.returncode != 0:
        said = ran.stderr.strip().splitlines()
        raise SplitRefused(f"git could not clone {link.url}. {said[-1] if said else ''}")
    return _own_records(folder), True


def _own_records(folder: Path) -> Path:
    """Refuse a copy whose .seams folder links elsewhere, since Seams writes its proof and token record in there."""
    records = folder / ".seams"
    if records.is_symlink() or any(path.is_symlink() for path in records.rglob("*")):
        raise SplitRefused(f"{folder.name} has links inside its .seams folder, which could make Seams write outside the copy. "
                           "Nothing was changed")
    return folder


def _origin(folder: Path) -> str:
    if not (folder / ".git").exists():
        return ""
    ran = subprocess.run(["git", "config", "--get", "remote.origin.url"], cwd=folder, capture_output=True, encoding="utf-8", check=False)
    return _place(ran.stdout.strip())


def _place(url: str) -> str:
    """Reduce https and ssh spellings of one address to the same words."""
    return re.sub(r"^(https://|ssh://)?(git@)?", "", url).replace(":", "/").removesuffix("/").removesuffix(".git").lower()
