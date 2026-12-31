"""Test that seams apply --package makes an agreed JS or TS candidate an npm workspace package without breaking callers."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from own_source import source_file
from test_package_apply import (  # noqa: F401  (clean_git is autouse, no_model_or_network is asked for by name)
    _files,
    _git,
    _recording_proxy,
    _seams,
    clean_git,
    no_model_or_network,
)

import codeseams.js_files.js_helper
from codeseams.exits import ExitCode
from codeseams.js_files.js_helper import HelperError, find_node
from codeseams.package_map.package_map_js import js_exports

ROOT = Path(__file__).parents[1]
TS_MORPH = ROOT / "js" / "node_modules" / "ts-morph" / "dist" / "ts-morph.js"
FILLER = "const TABLE = [\n" + "".join(f"  {number},\n" for number in range(60)) + "];\nexport const SIZE = TABLE.length;\n"
MONEY = ("// Convert and format money amounts for display.\nexport const CURRENCY = \"EUR\";\n\n"
         "export interface Price {\n  cents: number;\n}\n\n"
         "export function formatPrice(cents: number): string {\n  return `${whole(cents)} ${CURRENCY}`;\n}\n\n"
         "export function parsePrice(text: string): number {\n  return Math.round(Number(text.split(\" \")[0]) * 100);\n}\n\n"
         "export function round(cents: number): number {\n  return Math.round(cents);\n}\n\n"
         "function whole(cents: number): string {\n  return (cents / 100).toString();\n}\n\n"
         "export default class Money {\n  cents = 0;\n}\n\n" + FILLER)
CHECK = """import { readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { label } from "./src/cart.ts";
import { slugLine } from "./src/orders.ts";

const same = (a, b) => {
  if (a !== b) {
    throw new Error(`${a} is not ${b}`);
  }
};
same(label(150), "1.5 EUR!100");
same(slugLine("A b"), "a-b|A B!");
const walk = (dir) => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  if (name === "node_modules" || name.startsWith(".")) {
    return [];
  }
  return statSync(path).isDirectory() ? walk(path) : [path];
});
for (const file of walk(".").filter((path) => path.endsWith(".test.ts"))) {
  await import(pathToFileURL(file).href);
}
console.log("ok");
"""
# Node runs this shop's TypeScript as it is, so every import names its .ts file.
SHOP = {
    "package.json": '{\n  "name": "shop",\n  "version": "1.0.0",\n  "private": true,\n  "type": "module"\n}\n',
    "seams.toml": '[proof]\ntest_command = "node check.mjs"\n',
    "check.mjs": CHECK,
    "src/money.ts": MONEY,
    # A test outside the module. It imports a name no other code uses, so the old path must still give it.
    "src/money.test.ts": 'import { round } from "./money.ts";\n\nif (round(1.4) !== 1) {\n  throw new Error("round");\n}\n',
    "src/textkit/index.ts": '// Clean up text for slugs and headings.\nexport * from "./clean.ts";\n',
    "src/textkit/clean.ts": ('import { WORDS } from "./table.ts";\n\nexport function slugify(text: string): string {\n'
                             '  return text.toLowerCase().split(" ").join("-");\n}\n\n'
                             "export function shout(text: string): string {\n"
                             '  return text.toUpperCase() + "!".repeat(WORDS.length > 0 ? 1 : 0);\n}\n'),
    "src/textkit/table.ts": "export const WORDS = [\n" + "".join(f'  "w{number}",\n' for number in range(60)) + "];\n",
    # A test inside the directory module. It moves with it, and its import of a shared helper is rebased.
    # A test inside the directory module. It moves with it and imports only the module, so the package stands alone.
    "src/textkit/__tests__/clean.test.ts": ('import { slugify } from "../clean.ts";\n\n'
                                            'if (slugify("A b") !== "a-b") {\n  throw new Error("slugify");\n}\n'),
    "tests/helpers.ts": ("export function same(a: unknown, b: unknown): void {\n  if (a !== b) {\n"
                         "    throw new Error(`${String(a)} is not ${String(b)}`);\n  }\n}\n"),
    "src/orders.ts": ('import { slugify } from "./textkit/clean.ts";\nimport { shout } from "./textkit/index.ts";\n\n'
                      'export function slugLine(text: string): string {\n  return slugify(text) + "|" + shout(text);\n}\n'),
    "src/cart.ts": ('import Money, { formatPrice, type Price } from "./money.ts";\nimport * as m from "./money.ts";\n\n'
                    "export function label(cents: number): string {\n  const price: Price = { cents };\n"
                    '  return formatPrice(price.cents) + "!" + m.parsePrice("1.00") + (new Money().cents === 0 ? "" : "?");\n'
                    "}\n"),
}
TSCONFIG = json.dumps({"compilerOptions": {
    "strict": True, "noEmit": True, "isolatedModules": True, "module": "esnext", "moduleResolution": "bundler",
    "target": "es2022", "types": [], "paths": {"@/*": ["./src/*"]}}}, indent=2) + "\n"
TYPECHECK = """// Type-check the shop with the ts-morph module named by SEAMS_TS_MORPH, and fail on any error.
import { pathToFileURL } from "node:url";

const { Project } = await import(pathToFileURL(process.env.SEAMS_TS_MORPH).href);
const project = new Project({ tsConfigFilePath: "tsconfig.json" });
const problems = project.getPreEmitDiagnostics();
if (problems.length > 0) {
  console.error(project.formatDiagnosticsWithColorAndContext(problems));
  process.exit(1);
}
"""
DEPRECATED = """// Print the deprecation notes TypeScript gives each named file.
import { pathToFileURL } from "node:url";

const { Project, ts } = await import(pathToFileURL(process.env.SEAMS_TS_MORPH).href);
const project = new Project({ tsConfigFilePath: "tsconfig.json" });
const service = project.getLanguageService().compilerObject;
for (const file of process.argv.slice(2)) {
  for (const note of service.getSuggestionDiagnostics(project.getSourceFileOrThrow(file).getFilePath())) {
    console.log(`${note.code} ${ts.flattenDiagnosticMessageText(note.messageText, " ")}`);
  }
}
"""


def _typed_shop() -> dict[str, str]:
    """Return the shop type-checked instead of run: bare import paths, and a tsconfig alias inside the textkit."""
    files = {name: re.sub(r'(from "[^"]+)\.ts"', r'\1"', text) if name.endswith(".ts") else text
             for name, text in SHOP.items() if name != "check.mjs"}
    files["src/textkit/clean.ts"] = files["src/textkit/clean.ts"].replace('"./table"', '"@/textkit/table"')
    files.update({"tsconfig.json": TSCONFIG, "typecheck.mjs": TYPECHECK,
                  "seams.toml": '[proof]\ntest_command = "node typecheck.mjs"\n'})
    return files


@pytest.fixture(autouse=True)
def node(monkeypatch, tmp_path) -> str:
    """Put Node and npm on the PATH with an empty npm cache of the test's own, or skip when this machine has none."""
    try:
        found = find_node()
    except HelperError:
        pytest.skip("Node is not installed here.")
    monkeypatch.setenv("PATH", f"{Path(found).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "own-npm-cache"))
    monkeypatch.setenv("SEAMS_TS_MORPH", str(TS_MORPH))
    return found


def _repo(root: Path, files: dict[str, str] | None = None, drop: tuple[str, ...] = (),
          base: dict[str, str] | None = None) -> Path:
    """Make a git repository with one commit holding the shop, changed by *files* and without *drop*."""
    for name, text in {**(base or SHOP), **(files or {})}.items():
        if name in drop:
            continue
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / ".gitattributes").write_text("* -text\n", encoding="utf-8")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "Start")
    return root


def _json(path: Path) -> dict:
    """Read a JSON file."""
    return json.loads(path.read_text(encoding="utf-8"))


def _node(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run Node in *root*."""
    return subprocess.run([find_node(), *arguments], cwd=root, capture_output=True, encoding="utf-8", check=False)


def _npm_install(root: Path, cache: Path) -> subprocess.CompletedProcess:
    """Run npm install offline against an empty cache, so it can only link the workspace."""
    return subprocess.run(["npm", "install", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
                           "--cache", str(cache)], cwd=root, capture_output=True, encoding="utf-8", check=False)


# Criterion 1. An npm workspace member, with the missing config created.

def test_apply_makes_an_npm_workspace_member_and_creates_the_missing_config(
        tmp_path: Path, monkeypatch, capsys, no_model_or_network) -> None:  # noqa: F811
    root = _repo(tmp_path / "shop")
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert "Made the package shop-money in packages/shop-money from src/money.ts, with 4 public names. " \
           "Import it as shop-money." in out
    assert "Run npm install to link the package into node_modules." in out and "Model calls: 0. Tokens: 0. Cost: 0." in out
    manifest = _json(root / "package.json")
    assert manifest["workspaces"] == ["packages/shop-money"]
    assert manifest["dependencies"] == {"shop-money": "^0.1.0"}
    assert list(manifest)[:4] == ["name", "version", "private", "type"]
    assert _git(root, "status", "--porcelain") == ""
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").startswith("seams/apply-")


def test_a_workspaces_pattern_that_already_matches_is_not_added_again(tmp_path: Path, monkeypatch, capsys) -> None:
    manifest = '{\n    "name": "shop",\n    "type": "module",\n    "workspaces": ["packages/*"]\n}\n'
    root = _repo(tmp_path / "shop", {"package.json": manifest})
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    text = (root / "package.json").read_text(encoding="utf-8")
    assert json.loads(text)["workspaces"] == ["packages/*"]
    assert text.startswith('{\n    "name": "shop",')


def test_a_repository_with_no_package_json_gets_a_private_root(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop", drop=("package.json",))
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert _json(root / "package.json") == {"name": "shop", "private": True, "workspaces": ["packages/shop-money"],
                                            "dependencies": {"shop-money": "^0.1.0"}}


def test_the_proof_sees_installed_packages_and_never_commits_them(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop", {"check.mjs": 'import "left-pad-ish";\n' + CHECK, ".gitignore": "node_modules/\n"})
    installed = root / "node_modules" / "left-pad-ish"
    installed.mkdir(parents=True)
    (installed / "package.json").write_text('{"name": "left-pad-ish", "main": "index.js"}', encoding="utf-8")
    (installed / "index.js").write_text("", encoding="utf-8")
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert "node_modules" not in _git(root, "ls-files")
    assert (installed / "index.js").is_file()


def _npm_environment(log: Path, proxy: int) -> dict[str, str]:
    """Point every HTTP client at a recording proxy, and npm, twine, pip and uv at stubs that log each call."""
    stubs = log.parent / "stubs"
    stubs.mkdir()
    real = shutil.which("npm")
    for name in ("npm", "twine", "pip", "uv"):
        tail = f'exec "{real}" "$@"\n' if name == "npm" else "exit 1\n"
        (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{tail}', encoding="utf-8")
        (stubs / name).chmod(0o755)
    address = f"http://127.0.0.1:{proxy}"
    return {"HTTP_PROXY": address, "HTTPS_PROXY": address, "ALL_PROXY": address, "NO_PROXY": "",
            "npm_config_proxy": address, "npm_config_https_proxy": address, "npm_config_registry": address,
            "npm_config_cache": str(log.parent / "npm-cache"), "npm_config_update_notifier": "false",
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}


def test_npm_install_offline_succeeds_and_no_registry_or_publish_step_runs(tmp_path: Path, monkeypatch, capsys) -> None:
    """Criteria 1, 3 and 6. Apply updates the lock offline, npm install --offline links the package, nothing is fetched."""
    if shutil.which("npm") is None:
        pytest.skip("npm is not installed here.")
    server, seen = _recording_proxy()
    log = tmp_path / "tools" / "calls.log"
    log.parent.mkdir()
    for key, value in _npm_environment(log, server.getsockname()[1]).items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "shop"
    root.mkdir()
    (root / "package.json").write_text(SHOP["package.json"], encoding="utf-8")
    subprocess.run(["npm", "install", "--package-lock-only", "--offline"], cwd=root, check=True, capture_output=True)
    log.write_text("", encoding="utf-8")
    _repo(root, {"package-lock.json": (root / "package-lock.json").read_text(encoding="utf-8")})
    seen.clear()
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert seen == []
    calls = log.read_text(encoding="utf-8").splitlines()
    # Apply locks offline. Then the standalone-install step packs the package and installs it offline elsewhere.
    assert calls[0] == "npm install --package-lock-only --offline --ignore-scripts --no-audit --no-fund"
    assert [call.split()[:3] for call in calls[1:]] == [["npm", "pack", "--json"], ["npm", "install", "--offline"]]
    assert "packages/shop-money" in _json(root / "package-lock.json")["packages"]
    installed = _npm_install(root, tmp_path / "empty-cache")
    assert installed.returncode == 0, installed.stderr
    assert (root / "node_modules" / "shop-money").resolve() == (root / "packages" / "shop-money").resolve()
    probe = ('import * as pkg from "shop-money"; import * as old from "./src/money.ts";\n'
             "console.log(JSON.stringify(Object.keys(pkg).sort()));\n"
             "console.log(pkg.formatPrice === old.formatPrice, pkg.default === old.default, old.round(1.4));")
    ran = _node(root, "--input-type=module", "-e", probe)
    # Price is a type, so it has no value at run time. Every other public name is the old path's own object.
    assert ran.stdout.splitlines() == ['["default","formatPrice","parsePrice"]', "true true 1"], ran.stderr
    server.close()
    assert seen == []
    assert not any(word in line for line in calls for word in ("publish", "login", "upload", "twine", "pip", "uv "))


# Criterion 2. The package's own package.json.

def test_the_package_json_has_name_version_private_and_dependencies(tmp_path: Path, monkeypatch, capsys,
                                                                    npm_cache) -> None:
    files = {"package.json": ('{\n  "name": "@acme/shop",\n  "type": "module",\n  "engines": {"node": ">=18"},\n'
                              '  "dependencies": {"left-pad": "^1.3.0"},\n  "devDependencies": {"date-fns": "^3.6.0"}\n}\n'),
             "src/money.ts": MONEY.replace("display.\n", 'display.\nimport type { Locale } from "date-fns";\n', 1).replace(
                 "export interface Price {", "export interface Price {\n  locale?: Locale;")}
    root = _repo(tmp_path / "shop", files)
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/money.ts", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    manifest = _json(root / "packages/shop-money/package.json")
    assert (manifest["name"], manifest["version"], manifest["private"]) == ("@acme/shop-money", "0.1.0", True)
    assert manifest["dependencies"] == {"date-fns": "^3.6.0"}
    assert manifest["description"] == "Convert and format money amounts for display."
    assert (manifest["type"], manifest["engines"]) == ("module", {"node": ">=18"})
    assert _json(root / "package.json")["dependencies"] == {"left-pad": "^1.3.0", "@acme/shop-money": "^0.1.0"}


# Criterion 3. The public interface is exactly the names other code imports.

def test_the_exports_field_and_index_file_give_exactly_the_imported_names(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN
    # formatPrice, Price and default from `import Money, { formatPrice, type Price }`, parsePrice from `m.parsePrice`.
    expected = ["Price", "default", "formatPrice", "parsePrice"]
    assert json.loads("\n".join(out))["package"]["public_names"] == expected
    manifest = _json(root / "packages/shop-money/package.json")
    assert manifest["exports"] == {".": "./src/index.ts"} and manifest["main"] == manifest["types"] == "./src/index.ts"
    index = root / "packages/shop-money/src/index.ts"
    assert sorted(js_exports(index)) == expected
    assert index.read_text(encoding="utf-8").splitlines()[1:] == [
        'export { default, formatPrice, parsePrice } from "./money.ts";', 'export type { Price } from "./money.ts";']


def test_a_typescript_project_still_type_checks_with_bare_paths_and_an_alias(tmp_path: Path, monkeypatch, capsys) -> None:
    """Types go through `export type`, so isolatedModules passes, and an alias inside the module becomes relative."""
    # Plain Node cannot follow bare import paths, so this shop keeps no test inside the module.
    root = _repo(tmp_path / "shop", base=_typed_shop(), drop=("src/textkit/__tests__/clean.test.ts",))
    code, out, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/textkit", "--no-tests-ok")
    assert code is ExitCode.CLEAN, err
    assert "  pass     tests            node typecheck.mjs exited 0 before and after the moves." in out
    clean = (root / "packages/shop-textkit/src/textkit/clean.ts").read_text(encoding="utf-8")
    assert clean.startswith('import { WORDS } from "./table";\n')
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    assert (root / "packages/shop-money/src/index.ts").read_text(encoding="utf-8").splitlines()[1:] == [
        'export { default, formatPrice, parsePrice } from "./money";', 'export type { Price } from "./money";']
    assert _node(root, "typecheck.mjs").returncode == 0


# Criterion 4. Old paths re-export the same names, each tagged @deprecated with the new path.

def test_old_paths_re_export_every_name_with_a_deprecated_tag_naming_the_package(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    shim = (root / "src/money.ts").read_text(encoding="utf-8").splitlines()
    names = [line.strip().rstrip(",") for line in shim if re.fullmatch(r"  \w+,", line)]
    assert names == ["CURRENCY", "SIZE", "default", "formatPrice", "parsePrice", "round", "Price"]
    for name in names:
        tag = shim[shim.index(f"  {name},") - 1]
        assert tag.startswith("  /** @deprecated Moved ") and "the package shop-money" in tag, name
    assert '  /** @deprecated Moved to the package shop-money. Import formatPrice from "shop-money" instead. */' in shim
    assert '} from "../packages/shop-money/src/money.ts";' in shim and "export type {" in shim
    probe = ('import * as old from "./src/money.ts"; import * as moved from "./packages/shop-money/src/money.ts";\n'
             "console.log(Object.keys(moved).every((name) => old[name] === moved[name]), "
             "JSON.stringify(Object.keys(old)) === JSON.stringify(Object.keys(moved)));")
    assert _node(root, "--input-type=module", "-e", probe).stdout.split() == ["true", "true"]


def test_typescript_reports_each_old_import_as_deprecated(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop", base=_typed_shop())
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    (root / "deprecated.mjs").write_text(DEPRECATED, encoding="utf-8")
    notes = _node(root, "deprecated.mjs", "src/cart.ts").stdout.splitlines()
    # `import Money from` takes the default export, which TypeScript names default.
    for name in ("default", "formatPrice", "Price", "parsePrice"):
        assert f"6385 '{name}' is deprecated." in notes, notes


def test_a_directory_module_keeps_every_old_file_path(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "src/textkit")
    assert code is ExitCode.CLEAN, err
    for old in ("src/textkit/index.ts", "src/textkit/clean.ts", "src/textkit/table.ts"):
        text = (root / old).read_text(encoding="utf-8")
        new = old.replace("src/textkit/", "packages/shop-textkit/src/textkit/")
        assert (root / new).is_file() and f'}} from "../../{new}";' in text and "@deprecated" in text
    assert not (root / "src/textkit/__tests__").exists()
    assert (root / "packages/shop-textkit/src/textkit/__tests__/clean.test.ts").is_file()
    assert (root / "packages/shop-textkit/src/index.ts").read_text(encoding="utf-8").splitlines()[1:] == [
        'export { shout, slugify } from "./textkit/index.ts";']
    assert _node(root, "check.mjs").stdout.strip() == "ok"


# Criterion 5. The README.

def test_the_readme_says_what_it_is_for_when_to_use_it_and_every_public_name(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")[0] is ExitCode.CLEAN
    sections = (root / "packages/shop-money/README.md").read_text(encoding="utf-8").split("\n## ")
    assert sections[0] == "# shop-money\n"
    assert [section.splitlines()[0] for section in sections[1:]] == [
        "Purpose", "When to use", "Public names", "Old import path"]
    assert "Convert and format money amounts for display." in sections[1]
    assert ("Use it when your code needs `Price`, `default`, `formatPrice` and `parsePrice`. Import it with "
            '`import shopMoney, { Price, formatPrice, parsePrice } from "shop-money";`.') in sections[2]
    for name in ("Price", "default", "formatPrice", "parsePrice"):
        assert f"- `{name}`" in sections[3]


# Refusals change nothing.

LEGACY = ('"use strict";\n' + "".join(f"function e{n}(value) {{\n  return value;\n}}\n\n" for n in range(1, 4))
          + "module.exports = { e1, e2, e3 };\n" + FILLER.replace("export const", "const"))


@pytest.mark.parametrize(("files", "wanted", "said"), [
    ({}, "cart", "cart is not a package candidate, so there is nothing agreed to make."),
    ({"src/money.ts": 'import type { Locale } from "date-fns";\n' + MONEY}, "money",
     "src/money.ts imports date-fns, which the root package.json does not list"),
    ({"pnpm-workspace.yaml": "packages:\n  - libs/*\n"}, "money", "This repository uses pnpm (pnpm-workspace.yaml"),
    ({"yarn.lock": "# yarn\n"}, "money", "This repository uses yarn (yarn.lock is there)."),
    ({"packages/shop-money/notes.txt": "taken\n"}, "money",
     "The new package would be called shop-money, but packages/shop-money already exists."),
    ({"package.json": '{"name": "shop", "workspaces": {"packages": ["libs/*"]}}\n'}, "money", "the form yarn uses"),
    ({"package.json": '{"name": "shop", "workspaces": ["packages/*", "!packages/shop-money"]}\n'}, "money",
     "package.json workspaces leave out packages/shop-money"),
    ({"src/legacy.js": LEGACY, "src/use-legacy.js": 'const { e1, e2 } = require("./legacy.js");\n'}, "legacy",
     "src/legacy.js uses CommonJS (module.exports), and Seams makes packages from ES modules only."),
    ({"src/side.ts": "// Side effects.\n" + FILLER, "src/use-side.ts": 'import "./side.ts";\n'}, "side",
     "Other code uses src/side.ts only as a whole module"),
])
def test_a_refusal_exits_1_and_changes_nothing(tmp_path: Path, monkeypatch, capsys, files, wanted, said) -> None:
    root = _repo(tmp_path / "shop", files)
    before = (_git(root, "rev-parse", "HEAD"), _git(root, "branch", "--list"), _files(root))
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", wanted)
    assert code is ExitCode.PROBLEMS_FOUND, err
    assert said in " ".join(err) and err[-1].endswith("Nothing was changed.")
    assert (_git(root, "rev-parse", "HEAD"), _git(root, "branch", "--list"), _files(root)) == before


# Criterion 6. The proof, rollback and undo of apply cover the new package.

def test_the_proof_checks_moved_definitions_and_old_imports(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    code, out, _ = _seams(root, monkeypatch, capsys, "apply", "--json", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.CLEAN
    report = json.loads("\n".join(out))
    checks = {check["check"]: check for check in report["proof"]["checks"]}
    assert [checks[name]["status"] for name in ("tests", "syntax trees", "old imports", "cycles")] == ["pass"] * 4
    assert checks["syntax trees"]["evidence"].startswith("9 moved definitions compared")
    assert report["package"]["language"] == "javascript" and report["usage"]["calls"] == 0
    message = _git(root, "log", "-1", "--format=%B")
    assert "Make src/money.ts the package shop-money" in message and "Seams-Apply: seams/apply-" in message


def test_a_failed_proof_restores_the_whole_tree(tmp_path: Path, monkeypatch, capsys) -> None:
    proof = ('[proof]\ntest_command = "node check.mjs"\n'
             'output_commands = ["node -e \\"console.log(require(\'fs\').existsSync(\'packages\'))\\""]\n')
    root = _repo(tmp_path / "shop", {"seams.toml": proof})
    before = (_git(root, "rev-parse", "HEAD"), _files(root))
    code, _, err = _seams(root, monkeypatch, capsys, "apply", "--package", "money", "--no-tests-ok")
    assert code is ExitCode.PROBLEMS_FOUND
    assert "The proof failed at output commands." in " ".join(err)
    assert (_git(root, "rev-parse", "HEAD"), _files(root)) == before
    assert _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    kept = [line.strip() for line in _git(root, "branch", "--list", "seams/failed-*").splitlines()]
    assert len(kept) == 1 and "packages/shop-money/package.json" in _git(root, "show", "--name-only", kept[0])


def test_undo_after_the_package_restores_the_starting_tree(tmp_path: Path, monkeypatch, capsys) -> None:
    root = _repo(tmp_path / "shop")
    start_tree = _git(root, "rev-parse", "HEAD^{tree}")
    before = _files(root)
    assert _seams(root, monkeypatch, capsys, "apply", "--package", "src/textkit")[0] is ExitCode.CLEAN
    assert (root / "packages/shop-textkit").is_dir()
    code, _, err = _seams(root, monkeypatch, capsys, "undo")
    assert code is ExitCode.CLEAN, err
    assert _git(root, "rev-parse", "HEAD^{tree}") == start_tree
    assert _files(root) == before and not (root / "packages").exists()


# A Python repository never starts Node.

def test_choosing_a_python_candidate_never_starts_node(tmp_path: Path, monkeypatch) -> None:
    from test_package_apply import SHOP as PYTHON_SHOP

    from codeseams.packaging.package_apply import _spec
    from codeseams.packaging.package_spec import Spec
    from codeseams.model_rules.settings import load_settings

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a Python repository must never start Node")

    monkeypatch.setattr(codeseams.js_files.js_helper, "find_node", refuse)
    monkeypatch.setattr(codeseams.js_files.js_helper, "run_helper", refuse)
    root = tmp_path / "shop"
    for name, text in PYTHON_SHOP.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    spec = _spec(root, load_settings(root), "money", io.StringIO())
    assert isinstance(spec, Spec) and spec.dist == "shop-money"


def test_the_new_modules_have_docstrings_and_short_functions() -> None:
    for name in ("package_js_spec", "package_js_files", "package_js_make", "npm_workspace", "package_apply"):
        tree = ast.parse(source_file(name).read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), name
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno - node.lineno + 1 <= 40, f"{name}.{node.name}"
