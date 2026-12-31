# Every command and exit code

The [README](../README.md) shows how to use Seams step by step. This page has the details.

## Install with the language you already have

- Python projects. `pip install codeseams` or `uvx codeseams`. This needs Python 3.10 or later and never starts Node.
- JavaScript and TypeScript projects. `npx -y codeseams`. This needs Node 18 or later and never starts Python, pip
  or uv. The npm package carries one executable per platform (linux-x64, linux-arm64, darwin-arm64 and windows-x64)
  with the Python core packed inside, and reads JS and TS with the Node that runs it.

Both installs give the `seams` command. With npx, `npx -y codeseams score` runs `seams score`.

Before Seams starts, npx asks the npm registry on every run whether a newer codeseams is out, and uvx asks PyPI
once its cached answer is old. Only the package name is sent. To skip that, run `npx --prefer-offline -y codeseams
score`, or set `UV_OFFLINE=1` for uvx.

A project with both languages works in either install. Files of the language whose runtime is missing are left out
with one warning, and `seams apply` refuses a plan that would move them, changes nothing and exits 2. The npm install
looks for Python in `SEAMS_PYTHON` and then on the PATH, and the Python install looks for Node in `SEAMS_NODE` and
then on the PATH. Model providers that are not built in are Python plugins, so only the Python install loads them.

## Commands and exit codes

Every command exits 0 when all is well, 1 when it found problems and 2 when the config or a tool is broken. A command
stopped by a token or cost limit exits 3.

| Command | 0 | 1 | 2 |
| --- | --- | --- | --- |
| `seams score` | A score or the structure facts were printed, even when files were left out or no model was found. | Never. | A configured model that fails, or fewer than 10 usable questions. |
| `seams plan` | A plan was written, or `--check` found it valid. | `--check` found problems, such as unnamed modules. | The plan cannot be read or a helper failed. |
| `seams apply` | The moves were made and proven. | The proof failed or the tree was dirty. Nothing changed on your branch. | A runtime the plan needs is missing, or the config is broken. Nothing changed. |
| `seams undo` | The last apply was undone. | There was nothing to undo, or the tree was dirty or a revert conflicted. Nothing changed. | There is no git repository with a commit, or git revert failed. |
| `seams check` | PACKAGES.md matches the code. | It does not. | The workspace config cannot be read. |
| `seams packages` | The candidates or the map were printed. | Never. | The workspace config cannot be read. |
| `seams packages NAME` | The proposal for that one was printed. | It is not a candidate. | The model or the workspace config failed. |
| `seams models test` | The test finished, whether the model ranked the two layouts the right way or the wrong way. | Never. | No model was found or it did not answer, or too many answers were unusable. Nothing is stored. |
| `seams models list` | Installed providers and configured presets were printed. | Never. | Provider discovery found duplicate names. |
| `seams split` | The file was split on a new branch with the proof passed, or the report said why it was left alone. | The split failed its proof. Your branch is as it was, and the attempt is kept on its own branch. | The file was not found, no model or test command is set (without `--force`), or the tests already fail. Nothing changed. |
| `seams folders` | The suggestions were printed, or no folder is crowded. With `--move`, the files that could move safely did, on a new branch. | With `--move`, the tests failed or the tree was dirty. Your branch is as it was. | No model was found or it did not answer, the folder holds no code, `--move` found no tests to run, or the file given to `--use` cannot be read. |
| `seams explain` | The explanation was printed, and saved with `--save`. | There is no part with that name. | There is no Python, JavaScript or TypeScript code here, or a configured model failed. |
| `seams usage` | The tokens used on this codebase were printed. | Never. | The record cannot be read. |
| `seams untangle` | An attempt passed the budget, the tests and the output check, and the split was kept. | All 3 attempts were rejected. Every file is as it was. | The function was not found, no test or output command covers it (without `--no-tests-ok`), the tests already fail, no model was found or it did not answer. Nothing changed. |

## Folders and packages

`seams folders --move` moves files and rewrites every import that led to them. In Python that covers absolute and relative
imports, `import a.b.c`, names in test mocks, and one `from x import a, b` that has to become two. A file stays where it is
when Seams can't be sure, for example when it uses `__file__`, a setting names it by its path, or people start it by its path.
Each one is listed with its reason. Then your tests run, before and after.

- `--packages` moves the files of each package `seams packages` found scattered around a folder. It needs no model.
- `--use FILE` takes the folders from a file in the shape `--json` writes, so you can change names and places first.

`seams apply --package NAME --bundled` makes a package your main one carries.

- Python. The folder moves to `packages/MAIN-NAME/src/` and keeps its import name, so no import changes. Your
  `pyproject.toml` lists it as part of the main package, and the main `__init__.py` gets one line that lets Python find
  it. `--with FOLDER` puts another folder in the same package. This needs hatchling as the build tool. Other build tools can
  still make separate packages, without `--bundled`.
- JavaScript and TypeScript. It becomes a workspace package that is also listed under `bundleDependencies`, so npm packs it
  inside your main one. The old import path keeps working.
- For Python, Seams then installs the small package with nothing else of your project and loads every file, and builds the main
  package and checks that everything is inside. If either fails, nothing changes.
- After a Python one, run `pip install -e .` again if that's how you installed the project.

## What seams explain reads

It finds the parts from your folders, packages and file names, and the ways in from your scripts, `bin` entries and files
people run. The file to start with is the one the other parts use most. `--facts` asks no model even when one is set. With a
model, only file names and each file's first line of description are sent, never code, and what it writes is kept
under `model_written` in the JSON.

## Tokens, cost and time

Every command that uses a model says what it should take before it starts, and `--estimate` stops right there without
sending anything. It works on `score`, `baseline`, `plan`, `untangle`, `split`, `folders`, `packages`, `explain` and `models test`,
and `--json` or `--format json` gives the numbers.

- Tokens. Seams builds the real prompts and counts their characters, so the tokens in are close from the start. The tokens
  out start as a guess from what the answer has to list. After one run they come from what your model really wrote. When a
  model gives an answer Seams can't use, Seams asks once more, and the estimate leaves that out.
  In our tests with Gemma 4, four splits landed within 8% of the estimate. A whole `seams score` with nothing to learn
  from yet took 77,000 tokens against an estimate of 62,000.
- Time. This is the tokens divided by how fast your model has been on this machine, so there's no time until it has
  answered once. It covers the waiting for the model. The time your tests take is shown on its own.
- What it learns is kept in `~/.config/seams/history.json`, shared by all your projects. `SEAMS_STATE_DIR` moves it. It
  holds model names, commands, token counts and seconds.

`seams usage` adds up every model call Seams made on a codebase. The record is `.seams/local/usage.jsonl`, one line for
each call with the time, command, model, tokens, cost and seconds. It holds no code, git ignores it and it never leaves
your machine. Delete it to start from zero.

Limits count tokens in and out together, and work for local models too.

```toml
[tool.seams.limits]          # [limits] in seams.toml
tokens_per_run = 50000
tokens_per_day = 200000
tokens_per_month = 2000000
tokens_total = 10000000
```

- `--max-tokens 50k` on a command stands in for `tokens_per_run`.
- A job whose estimate doesn't fit is refused before anything is sent. After that each call is checked before it goes out,
  so a limit stops the call that would pass it and not the one after. When there's little room left, the model gets a
  shorter allowance for its answer.
- A stopped run exits 3. Your files are as they were. When `seams split` is going through a whole project, the files it had
  already split stay split, since each one was tested and committed on its own.
- The limits belong to one codebase, and calls from `seams mcp` count too. One MCP session is one run.
- When a provider reports no token counts, Seams counts 1 token for every 4 characters and says so. A call that fails
  counts as 0 tokens, though the provider may still charge for it.

`--max-cost 0.50` does the same in US dollars for one run, for models with a price.

## Test your model first

`seams models test` runs the guessing job on a small sample app that ships with Seams. The same 30 questions run on a
better layout, with one job per file, and on a worse one, with a few grab-bag files. It prints right first time,
seconds per question, calls and cost, and whether the model reads fewer lines on the better layout (at least 10%
fewer is the right way). `--format json` writes the same result as JSON. A wrong ranking is stored in
`.seams/models.json`, and `seams plan` with that model config warns that its predicted score is unreliable until a
test passes. It uses the guess model, `[tool.seams.model.guess]`, or a local Ollama or LM Studio model when none is
set. `[tool.seams] purpose_lines = false` makes the model guess from file paths alone.
