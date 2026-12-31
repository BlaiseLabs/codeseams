"""Never write a key out. A canary key set through each config route never shows in any output, at the debug level.

Each route runs score, `seams models test`, apply and undo in a fresh process with `--log-level debug`, a log file and
SEAMS_LOG=debug, once with a working fake server, once with a server that rejects the key and echoes every header,
once with nothing listening, and once with the canary on a malformed settings line. The test then reads stdout,
stderr, the log file, every file the run made or changed in the project, a fake home and the temp folder, the names
of those files, and the git history. No output may hold the canary, its URL-encoded or base64 forms, or any 8
characters in a row from it.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote, unquote_plus

import pytest
from model_servers import fake_server, free_port

from codeseams.js_files.js_helper import NodeMissing, find_node
from codeseams.model_rules import key_guard
from codeseams.model_rules.key_guard import PLACEHOLDER, mask_config, mask_headers, scrub

ROOT = Path(__file__).parents[1]
CANARY = "sk-TEST-CANARY-0001"
# A second canary with reserved characters, so its URL-encoded form differs from the key itself.
RESERVED_CANARY = "sk-TEST-CANARY-0001+/=&%"
VARIABLE = "SEAMS_CANARY_KEY"
IDENTITY = {"GIT_AUTHOR_NAME": "Seams Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Seams Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
FILES = {f"app/{name}.py": f'"""The {name} file, which works out the {name} total."""\n\n\n'
                           f'def {name}_total(items):\n    """Add up the {name} items."""\n    return sum(items)\n'
         for name in ("tea", "cake", "bread", "milk")}
FILES["app/__init__.py"] = '"""The shop app."""\n'
PLAN = "version = 1\nseed = 0\n" + "".join(
    f'\n[[module]]\nname = "{name}_sums"\npurpose = "Works out the {name} total."\n'
    f'members = ["app/{name}.py::{name}_total"]\n' for name in ("tea", "cake", "bread", "milk"))
COMMANDS = (["score"], ["models", "test"], ["apply"], ["undo"])


# What counts as the key in an output.


def pieces(key: str) -> list[str]:
    """Every run of 8 characters from the key. The key itself holds each of them."""
    return [key[index:index + 8] for index in range(len(key) - 7)]


def base64_runs(text: str) -> list[bytes]:
    """Decode every run of base64 letters at each of the four alignments, standard and URL-safe alike."""
    decoded = []
    for run in re.findall(r"[A-Za-z0-9+/_\-]{11,}", text):
        standard = run.replace("-", "+").replace("_", "/")
        for start in range(4):
            chunk = standard[start:]
            chunk = chunk[: len(chunk) - len(chunk) % 4]
            try:
                decoded.append(base64.b64decode(chunk))
            except (binascii.Error, ValueError):
                continue
    return decoded


def leaks(text: str, key: str) -> list[str]:
    """Name each form of the key found in the text: plain, URL-encoded, base64 or any 8 characters in a row."""
    found = [f"piece {piece!r}" for piece in pieces(key) if piece in text]
    for name, form in (("URL-encoded", quote(key, safe="")), ("form-encoded", quote_plus(key))):
        if form in text:
            found.append(name)
    for decoded in (unquote(text), unquote_plus(text)):
        found += [f"URL-decoded piece {piece!r}" for piece in pieces(key) if piece in decoded]
    for raw in base64_runs(text):
        found += [f"base64 piece {piece!r}" for piece in pieces(key) if piece.encode() in raw]
    return sorted(set(found))


def test_the_leak_check_finds_every_form_it_is_meant_to_find() -> None:
    """The check is only worth something if it catches the forms the criterion lists."""
    for key in (CANARY, RESERVED_CANARY):
        for prefix in ("", "x", "xy", "Bearer ", "Authorization: Bearer "):
            blob = (prefix + key).encode()
            assert leaks(f"head {base64.b64encode(blob).decode()} tail", key)
            assert leaks(f"head {base64.urlsafe_b64encode(blob).decode()} tail", key)
        assert leaks(quote(key, safe=""), key) and leaks(quote_plus(key), key)
        assert leaks("…" + key[3:11] + "…", key)
        assert not leaks("seams DEBUG POST http://127.0.0.1:1/v1 with headers {'Authorization': '[key hidden]'}", key)


# The scrubber and the masks on their own.


@pytest.fixture(autouse=True)
def clean_keys():
    """Start and end every test with no key remembered, as a fresh process would."""
    key_guard.forget_all()
    yield
    key_guard.forget_all()


@pytest.mark.parametrize("key", [CANARY, RESERVED_CANARY])
def test_scrub_hides_the_key_its_encodings_and_any_8_characters_of_it(key: str) -> None:
    key_guard.remember(key)
    texts = [key, f"Bearer {key}", quote(key, safe=""), quote_plus(key), key[2:12], f"…{key[-9:]}…",
             *(base64.b64encode((prefix + key).encode()).decode() for prefix in ("", "a", "ab", "Bearer ")),
             *(base64.urlsafe_b64encode((prefix + key).encode()).decode()
               for prefix in ("", "a", "ab", "Authorization: Bearer "))]
    for text in texts:
        hidden = scrub(f"before {text} after")
        assert not leaks(hidden, key), (text, hidden)
        assert PLACEHOLDER in hidden


def test_the_placeholder_is_one_fixed_string_that_shows_nothing_of_the_key() -> None:
    key_guard.remember(CANARY)
    key_guard.remember("another-long-secret-value-0123456789")
    assert scrub(CANARY) == scrub("another-long-secret-value-0123456789") == PLACEHOLDER == "[key hidden]"


def test_request_headers_are_masked_in_full_before_a_log_sees_them() -> None:
    """Key headers are replaced in full even when Seams never saw the key before, at every level."""
    headers = {"Authorization": f"Bearer {CANARY}", "x-api-key": CANARY, "x-goog-api-key": CANARY,
               "Content-Type": "application/json", "anthropic-version": "2023-06-01"}
    masked = mask_headers(headers)
    assert masked == {"Authorization": PLACEHOLDER, "x-api-key": PLACEHOLDER, "x-goog-api-key": PLACEHOLDER,
                      "Content-Type": "application/json", "anthropic-version": "2023-06-01"}


def test_config_echoes_are_masked_in_full_and_keep_the_variable_name() -> None:
    table = {"provider": "openai_compatible", "base_url": f"https://u:{CANARY}@example.invalid/v1",
             "api_key_env": VARIABLE, "api_key": CANARY, "Token": CANARY, "argv": ["m", "--key", CANARY],
             "guess": {"secret": CANARY, "model": "m"}}
    masked = mask_config(table)
    assert masked["api_key_env"] == VARIABLE and masked["api_key"] == masked["Token"] == PLACEHOLDER
    assert masked["guess"] == {"secret": PLACEHOLDER, "model": "m"}
    assert not leaks(repr(masked), CANARY)


def test_a_key_in_a_command_list_is_refused_like_any_other_key_in_a_file(tmp_path, monkeypatch, capsys) -> None:
    from codeseams.cli import run

    (tmp_path / "seams.toml").write_text(f'[model]\nprovider = "command"\nargv = ["m", "--key", "{CANARY}"]\n')
    monkeypatch.chdir(tmp_path)
    assert run(["score", "--facts"]) == 2
    printed = capsys.readouterr()
    assert "[model] argv looks like a model key" in printed.err and not leaks(printed.out + printed.err, CANARY)


def test_an_unexpected_error_exits_2_with_its_message_and_traceback_scrubbed(monkeypatch, capsys, tmp_path) -> None:
    """A crash that carries the key in its message still prints no part of it, even with the traceback logged."""
    from codeseams import cli

    monkeypatch.setenv(VARIABLE, CANARY)
    (tmp_path / "seams.toml").write_text(_model("http://127.0.0.1:9", ""))
    monkeypatch.chdir(tmp_path)

    def crash(*_: object) -> None:
        raise RuntimeError(f"boom with {os.environ[VARIABLE]} inside")

    monkeypatch.setattr(cli, "_dispatch", crash)
    log = tmp_path / "run.log"
    assert cli.run(["--log-level", "debug", "--log-file", str(log), "score"]) == 2
    printed = capsys.readouterr()
    everything = printed.out + printed.err + log.read_text()
    assert "Internal error: RuntimeError" in printed.err and "Traceback" in everything
    assert not leaks(everything, CANARY), leaks(everything, CANARY)


def test_a_bad_log_level_exits_2_in_one_line(monkeypatch, capsys, tmp_path) -> None:
    from codeseams.cli import run

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SEAMS_LOG", "loud")
    assert run(["score", "--facts"]) == 2
    assert capsys.readouterr().err.startswith("Log error: The log level must be one of error, warning, info, debug.")


# Every route, command and failure, in a fresh process.


def _proof(file_name: str) -> str:
    table = "[proof]" if file_name == "seams.toml" else "[tool.seams.proof]"
    return f'{table}\ntest_command = "python -c pass"\n'


def _model(url: str, prefix: str, extra: str = "") -> str:
    return (f'[{prefix}model]\nprovider = "openai_compatible"\nbase_url = "{url}/v1"\nmodel = "m"\n'
            f'api_key_env = "{VARIABLE}"\n{extra}')


# Each route gives the settings files it writes and the variable that carries the key. Seams takes keys only from
# the variable named in api_key_env (or a provider's default variable), so a key written in a file is a route too,
# and it must stop loading without showing the key. Seams has no command-line flag for a key.
def _routes(url: str) -> dict[str, tuple[dict[str, str], str]]:
    pyproject = '[project]\nname = "shop"\nversion = "0.1.0"\n\n'
    return {
        "seams.toml": ({"seams.toml": _proof("seams.toml") + _model(url, "")}, VARIABLE),
        "pyproject.toml": ({"pyproject.toml": pyproject + _proof("p") + _model(url, "tool.seams.")}, VARIABLE),
        "plan and guess tables": ({"pyproject.toml": pyproject + _proof("p") + (
            f'[tool.seams.model]\nprovider = "openai_compatible"\nbase_url = "{url}/v1"\nmodel = "m"\n'
            f'[tool.seams.model.plan]\napi_key_env = "{VARIABLE}"\n[tool.seams.model.guess]\n'
            f'api_key_env = "{VARIABLE}"\n')}, VARIABLE),
        "user providers file": ({"home/.config/seams/providers.toml": (
            f'[providers.cloud]\ntype = "openai_compatible"\nbase_url = "{url}/v1"\nmodel = "m"\n'
            f'api_key_env = "{VARIABLE}"\n'),
            "seams.toml": _proof("seams.toml") + '[model]\nprovider = "cloud"\n'}, VARIABLE),
        "project preset": ({"seams.toml": _proof("seams.toml") + (
            f'[providers.cloud]\ntype = "openai_compatible"\nbase_url = "{url}/v1"\nmodel = "m"\n'
            f'api_key_env = "{VARIABLE}"\n\n[model]\nprovider = "cloud"\n')}, VARIABLE),
        "anthropic default variable": ({"seams.toml": _proof("seams.toml") + (
            f'[model]\nprovider = "anthropic"\nbase_url = "{url}"\nmodel = "m"\n')}, "ANTHROPIC_API_KEY"),
        "gemini default variable": ({"seams.toml": _proof("seams.toml") + (
            f'[model]\nprovider = "gemini"\nbase_url = "{url}"\nmodel = "m"\n')}, "GEMINI_API_KEY"),
        "written in the file": ({"seams.toml": _proof("seams.toml") + _model(url, "", 'api_key = "{key}"\n')},
                                VARIABLE),
    }


def _malformed(files: dict[str, str], key: str) -> dict[str, str]:
    """Break the file that names the key with an unclosed string holding the key, where a parser error would point."""
    name = "home/.config/seams/providers.toml" if "home/.config/seams/providers.toml" in files else (
        "seams.toml" if "seams.toml" in files and "[model]" in files["seams.toml"] else "pyproject.toml")
    return {**files, name: files[name] + f'api_key = "{key}\n'}


def _snapshot(*folders: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for folder in folders for path in folder.rglob("*") if path.is_file()}


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, encoding="utf-8", check=True,
                          env={**os.environ, **IDENTITY}).stdout


def _make(tmp_path: Path, files: dict[str, str], key: str) -> tuple[Path, Path, Path]:
    """Lay out the repository, its fake home and temp folder, and commit the code and settings."""
    repo, home, temp = tmp_path / "repo", tmp_path / "repo" / "home", tmp_path / "temp"
    temp.mkdir()
    for name, text in {**FILES, **files}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace("{key}", key), encoding="utf-8")
    (repo / ".gitignore").write_text("home/\n")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "-m", "Start")
    _git(repo, "tag", "start")
    (repo / "seams.plan.toml").write_text(PLAN)
    return repo, home, temp


def _environment(home: Path, temp: Path, variable: str, key: str) -> dict[str, str]:
    keep = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT") if name in os.environ}
    return {**keep, **IDENTITY, "HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(temp),
            "TEMP": str(temp), "TMP": str(temp), "XDG_CACHE_HOME": str(home / ".cache"),
            "PYTHONPATH": str(ROOT / "src"), "SEAMS_LOG": "debug", variable: key,
            "PYTHONDONTWRITEBYTECODE": "1"}


def _run_all(repo: Path, environment: dict[str, str], log: Path) -> list[tuple[list[str], int, str]]:
    """Run every command at the debug level and return each one's exit code and everything it printed."""
    results = []
    for command in COMMANDS:
        completed = subprocess.run(
            [sys.executable, "-m", "codeseams", "--log-level", "debug", "--log-file", str(log), *command],
            cwd=repo, env=environment, capture_output=True, encoding="utf-8", errors="replace", timeout=300, check=False)
        results.append((command, completed.returncode, completed.stdout + completed.stderr))
    return results


def _changed_outputs(before: dict[Path, bytes], after: dict[Path, bytes], tmp_path: Path) -> list[tuple[str, str]]:
    """Every file the runs made or changed, as text, and every new file name."""
    found = []
    for path, data in after.items():
        if before.get(path) != data:
            found.append((str(path), data.decode("utf-8", errors="replace")))
        found.append((f"name of {path}", str(path.relative_to(tmp_path))))
    return found


def _check_route(tmp_path: Path, route: str, failure: str, key: str) -> list[tuple[list[str], int, str]]:
    """Run one route with one failure mode and fail on any output that holds the key."""
    kind = "reject" if failure == "rejected key" else "lmstudio"
    with fake_server(kind, ["m"]) as server:
        url = f"http://127.0.0.1:{free_port()}" if failure == "network error" else server.url
        files, variable = _routes(url)[route]
        if failure == "malformed config":
            files = _malformed(files, key)
        repo, home, temp = _make(tmp_path, files, key)
        log = tmp_path / "logs" / "seams.log"
        log.parent.mkdir()
        before = _snapshot(repo, temp)
        results = _run_all(repo, _environment(home, temp, variable, key), log)
    outputs = [(" ".join(command) + f" (exit {code})", printed) for command, code, printed in results]
    outputs += _changed_outputs(before, _snapshot(repo, temp, log.parent), tmp_path)
    # The commits the runs made. The start commit holds the settings the test wrote, the key among them on some routes.
    outputs.append(("git history", _git(repo, "log", "--all", "-p", "--format=%H %s%n%b", "^start")))
    found = {name: leaks(text, key) for name, text in outputs if leaks(text, key)}
    assert not found, found
    assert server.seen or failure != "ok" or route == "written in the file", "no model call was made"
    return results


ROUTES = ("seams.toml", "pyproject.toml", "plan and guess tables", "user providers file", "project preset",
          "anthropic default variable", "gemini default variable", "written in the file")
FAILURES = ("ok", "rejected key", "network error", "malformed config")


@pytest.mark.parametrize("failure", FAILURES)
@pytest.mark.parametrize("route", ROUTES)
def test_no_output_holds_the_canary_for_any_route_command_or_failure(tmp_path: Path, route: str, failure: str) -> None:
    results = _check_route(tmp_path, route, failure, CANARY)
    codes = {" ".join(command): code for command, code, _ in results}
    if failure == "malformed config" or route == "written in the file":
        assert codes["score"] == codes["models test"] == codes["apply"] == 2
    if failure == "ok" and route != "written in the file":
        assert codes["models test"] in (0, 1) and codes["apply"] == 0 and codes["undo"] == 0, results
    if failure in ("rejected key", "network error") and route != "written in the file":
        assert codes["models test"] == 2 and codes["apply"] == 0


@pytest.mark.parametrize("failure", FAILURES)
def test_a_canary_with_reserved_characters_never_shows_either(tmp_path: Path, failure: str) -> None:
    """Its URL-encoded form differs from the key, so the encoded checks mean something."""
    _check_route(tmp_path, "seams.toml", failure, RESERVED_CANARY)


def test_the_debug_log_shows_each_request_with_its_key_header_masked(tmp_path: Path) -> None:
    """Request headers do reach the log at the debug level, and only as the placeholder."""
    results = _check_route(tmp_path, "pyproject.toml", "ok", CANARY)
    log = (tmp_path / "logs" / "seams.log").read_text()
    assert "seams DEBUG POST http://127.0.0.1:" in log and f"'Authorization': '{PLACEHOLDER}'" in log
    assert "'api_key_env': 'SEAMS_CANARY_KEY'" in log
    assert "seams DEBUG POST" in results[1][2]  # The same log goes to stderr.


def test_a_rejected_key_says_so_without_the_key_and_logs_the_echoed_headers_hidden(tmp_path: Path) -> None:
    results = _check_route(tmp_path, "anthropic default variable", "rejected key", CANARY)
    assert "HTTP 401" in results[1][2]
    log = (tmp_path / "logs" / "seams.log").read_text()
    assert "answered 401" in log and PLACEHOLDER in log


def test_a_javascript_repo_never_shows_the_canary_either(tmp_path: Path) -> None:
    """The same Python core serves JavaScript and TypeScript repos, so the rule holds there too."""
    with fake_server("lmstudio", ["m"]) as server:
        repo, home, temp = tmp_path / "web", tmp_path / "web" / "home", tmp_path / "temp"
        temp.mkdir()
        repo.mkdir()
        (repo / "package.json").write_text('{"name": "web"}\n')
        for name in ("tea", "cake", "bread"):
            (repo / f"{name}.js").write_text(f"// Works out the {name} total.\nexport function {name}Total(items) "
                                             "{\n  return items.length;\n}\n")
        (repo / "seams.toml").write_text(_model(server.url, ""))
        log = tmp_path / "seams.log"
        before = _snapshot(repo, temp)
        environment = _environment(home, temp, VARIABLE, CANARY)
        try:
            environment["SEAMS_NODE"] = find_node()
        except NodeMissing:
            pytest.skip("Node is not installed")
        printed = []
        for command in (["score"], ["models", "test"]):
            completed = subprocess.run(
                [sys.executable, "-m", "codeseams", "--log-file", str(log), *command], cwd=repo, env=environment,
                capture_output=True, encoding="utf-8", errors="replace", timeout=300, check=False)
            printed.append(completed.stdout + completed.stderr)
    assert server.seen
    outputs = [("printed", "\n".join(printed)), ("log", log.read_text())]
    outputs += _changed_outputs(before, _snapshot(repo, temp), tmp_path)
    assert not {name: leaks(text, CANARY) for name, text in outputs if leaks(text, CANARY)}
