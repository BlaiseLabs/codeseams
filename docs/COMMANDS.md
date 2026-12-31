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

Every command exits 0 when all is well, 1 when it found problems and 2 when the config or a tool is broken.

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
| `seams folders` | The suggestions were printed, or no folder is crowded. With `--move`, the files that could move safely did, on a new branch. | With `--move`, the tests failed or the tree was dirty. Your branch is as it was. | No model was found or it did not answer, the folder holds no code, or `--move` found no tests to run or met Python. |
| `seams untangle` | An attempt passed the budget, the tests and the output check, and the split was kept. | All 3 attempts were rejected. Every file is as it was. | The function was not found, no test or output command covers it (without `--no-tests-ok`), the tests already fail, no model was found or it did not answer. Nothing changed. |

## Test your model first

`seams models test` runs the guessing job on a small sample app that ships with Seams. The same 30 questions run on a
better layout, with one job per file, and on a worse one, with a few grab-bag files. It prints right first time,
seconds per question, calls and cost, and whether the model reads fewer lines on the better layout (at least 10%
fewer is the right way). `--format json` writes the same result as JSON. A wrong ranking is stored in
`.seams/models.json`, and `seams plan` with that model config warns that its predicted score is unreliable until a
test passes. It uses the guess model, `[tool.seams.model.guess]`, or a local Ollama or LM Studio model when none is
set. `[tool.seams] purpose_lines = false` makes the model guess from file paths alone.
