# Seams

I build a lot of my own self-hosted tools, and some of the files in them had grown to thousands of lines. Finding one
thing in a file like that means a lot of scrolling, and it only gets worse as the project grows.

So I started building Seams for my own projects. The point is to turn code an AI wrote, or code that just grew, back into
code a person can read. It finds the files that got too big, works out which parts belong together
and moves each part into its own file. Then it runs the project's own tests to check that everything still works the way it
did. I figured other people have files like that too, so it'd be great to open source it.

![A 3,776 line file splits into eight smaller ones and the tests still give the same result](https://raw.githubusercontent.com/BlaiseLabs/codeseams/main/docs/images/split.gif)

That's a real file from [OpenCLI](https://github.com/jackwener/opencli), split in a copy on my machine with Claude Sonnet
doing the planning. All 8,904 tests that passed before still pass after.

```
uvx codeseams score
npx -y codeseams score
```

The first line is for Python projects and the second is for JavaScript and TypeScript. You only need the one for the
language you use.

## Try it without changing anything

### Look at your own project

Run this inside any git project. It lists every file over 1,000 lines and how small each one could get. It doesn't need a
model and it doesn't touch your code.

```
$ seams split --report

click has 32 code files and 13,664 lines. 3 of them are over 1,000 lines.

     now   split  forced
   4,401   3,181   1,920  src/click/core.py, your call
   1,408       -       -  src/click/types.py, nothing in it is big enough to move
   1,024       -       -  src/click/termui.py, nothing in it is big enough to move
```

### Look at someone else's

Paste a link and Seams makes a copy and reads it. None of that project's code runs.

```
seams split https://github.com/pallets/click
```

### Ask why a file is hard to split

Name one file and it tells you what's holding it together, with examples from the code.

```
$ seams split src/click/core.py --report

RECOMMENDATION
  I'd leave it unless you want to force it. For free it only gets 28% smaller.
  Forced, it could get 56% smaller.
```

## Split a file that got too big

### 1. Install it

```
pip install codeseams
```

or

```
npm install -g codeseams
```

Python needs to be 3.10 or newer. Node needs to be 18 or newer.

### 2. Pick a model

Seams uses a language model to decide which functions belong together and what to call the new files. The model never
edits your code. A plain script does the moving.

If you have Ollama or LM Studio running, you're done. Seams finds it. To choose the model yourself, or to use a cloud one,
put this in `~/.config/seams/seams.toml` and every project will use it.

```toml
[model]
provider = "ollama"
model = "gemma4:12b-it-qat"
```

```toml
[model]
provider = "anthropic"
model = "the model you use"
api_key_env = "ANTHROPIC_API_KEY"
```

A small local model can do this. Gemma 4 12B on a 16 GB Mac took the file in the picture above from 3,776 lines to 439, and
the tests still passed. Its groups were rougher than Sonnet's though, and one of the new files came out at 1,362 lines.

`api_key_env` is the name of the variable your key is in. The key itself never goes in the file.

### 3. Split it

```
$ seams split clis/chatgpt/utils.js

  clis/chatgpt/utils.js went from 3,776 to 372 lines
     405  clis/chatgpt/deep-research.js
     438  clis/chatgpt/file-uploads.js
     681  clis/chatgpt/model-and-tool-selection.js
     403  clis/chatgpt/page-session.js
     512  clis/chatgpt/projects.js
     381  clis/chatgpt/prompt-sending.js
     652  clis/chatgpt/reply-reading.js
```

It works on a file full of classes or one full of loose functions. In Python, anything your tests swap out stays in the old
file, so those tests keep testing what they did before.

It works on a new branch, so your own branch stays as it was. Code in your project that imported from the old file still can. If a test
that passed before fails after, the split is thrown out.

If Seams can't tell how your tests run, say so with `--tests "npm test"`.

Leave out the file name and it goes through the whole project, one commit for each file.

### 4. Look at it, then keep it or take it back

```
git diff main
```

```
seams undo
```

### When it says to leave a file alone

You can overrule it. It lists every small edit it had to make, and your tests still have to pass.

```
seams split src/click/core.py --force
```

## Sort a folder with too many files in it

![A folder of loose files sorts itself into named subfolders](https://raw.githubusercontent.com/BlaiseLabs/codeseams/main/docs/images/folders.gif)

### 1. See what it would do

```
$ seams folders src

src holds 50 files. 7 subfolders would sort them.

  src/browser-daemon, 5 files
      Runs the bridge to the browser extension, shares sessions and site slots
      between commands, and diagnoses the connection.
      Needs 12 other files here, and 4 other files use it.
```

### 2. Move them

This works for Python, JavaScript and TypeScript.

```
seams folders src --move
```

Want a different name, or a file somewhere else? Save the suggestion, edit it and give it back. That way doesn't need a model.

```
seams folders src --json > folders.json
seams folders --use folders.json --move
```

Import paths get fixed and nothing else in the files changes. If a path inside a test had to change, you'll see it.

```
CHANGED IN TESTS, 25 paths in 14 files and nothing else
  src/browser.test.ts  ./runtime.js is now ./page-execution/runtime.js
```

If something Seams can't follow depends on where a file is, like a build script, the file stays put and it tells you why.

```
LEFT WHERE THEY ARE
  src/registry-api.ts, because package.json names it by its path
```

## Find your way around code you didn't write

```
seams explain
```

It tells you what the project is for, what its parts are, which file to open first in each one and why. It reads the code, so
it doesn't need a model. If you have one set, each part also gets a sentence in plain words. `seams explain PART` shows
one part, and `--save` keeps all of it as JSON.

## Turn part of your project into its own package

Some files don't need anything else in your project, so they could be a package that other people install.

### 1. See which parts could stand alone

```
seams packages
```

Sometimes the files for a package are there but they're scattered around a big folder. `seams packages` finds those too, and
this moves each set into a folder of its own.

```
seams folders --packages --move
```

### 2. Read the proposal for one of them

It tells you what the package would be for and who would want it. Nothing changes yet.

```
$ seams packages progress

Package proposal. @jackwener/opencli-progress

  Purpose: Download progress display: terminal progress bars, status updates.
  Who it's for: Developers building Node.js command-line tools that download batches of files and report progress in the terminal
  Exports: DownloadProgressTracker, formatBytes
  Dependencies: none
```

"Who it's for" is a suggestion from your model, so check that you agree with it.

### 3. Make it a package

The proposal ends with the command to run. The old import path keeps working, so the rest of your project doesn't change.

```
seams apply --package progress --no-tests-ok
```

Don't want one more thing to publish? Add `--bundled`. The code still gets its own folder, settings and README, but your main
package carries it, so people install one thing and get everything. In Python no import changes at all.

```
seams apply --package progress --bundled
```

Seams itself is built this way now. Five of its parts live in
[packages/](https://github.com/BlaiseLabs/codeseams/tree/main/packages), `pip install codeseams` brings them all, and you can
install just one from the repo.

## Keep an eye on tokens

Seams keeps count of what it uses on each project, so a big job never comes as a surprise. This works with local models too.

### 1. See what a job will take

Put `--estimate` after a command. It says what the job should take and stops before anything is sent.

```
$ seams split clis/chatgpt/utils.js --estimate

Estimate. 1 call to ollama/gemma4:12b-it-qat

  Tokens  about 5,600, 4,000 in and 1,600 out
  Cost    no price set for this model
  Time    about 3 minutes of waiting for the model
```

That job then took 5,233 tokens and 2 minutes 20 seconds. The first time you use a model the numbers are rougher, and
there's no time yet, because Seams doesn't know how fast your model is. It learns that from each run.

### 2. Set a limit

Put this in `seams.toml`, or under `[tool.seams.limits]` in `pyproject.toml`. Use the ones you want.

```toml
[limits]
tokens_per_run = 50000
tokens_per_day = 200000
tokens_per_month = 2000000
```

A job that won't fit doesn't start. If one runs into the limit part way, it stops before the call that would go over. For
a single run, `--max-tokens 50k` does the same.

### 3. See what you've used

```
$ seams usage

Tokens Seams has used on this codebase

                                 tokens        cost   runs  waiting
  Today                          18,821    no price      9  7 minutes

  seams split                    10,729    no price      3  5 minutes
  seams packages                  4,607    no price      4  50 seconds
  seams folders                   3,485    no price      2  70 seconds
```

## Keep it from getting messy again

### 1. Write down where you are today

```
seams baseline
```

Commit the file it makes, `.seams/baseline.json`. Everything that's already messy is on that list, so you won't get nagged
about it.

### 2. Check every commit

Put this in `.git/hooks/pre-commit` and make it executable.

```
#!/bin/sh
seams check
```

Only new problems stop a commit.

```
New problem. src/click/utils.py:describe_size has complexity 22, over the budget.
1 new problem beyond the baseline in .seams/baseline.json.
```

`seams check` works the same way in CI. It exits with 1 when there's a new problem.

## Give it to your coding agent

Seams runs as an MCP server, so an agent can ask where code should go and check its own work before it says it's done.

```json
{
  "mcpServers": {
    "seams": { "command": "seams", "args": ["mcp"] }
  }
}
```

In one test an agent was asked to write a badly tangled function on purpose. It checked its work with Seams, saw that it
failed and said so.

## Good to know

- It's early. Read the diff before you merge.
- Your project needs tests for Seams to prove a split is safe. Without them it only reports, unless you use `--force`.
- With a cloud model, file names, function names and sometimes pieces of code get sent to that provider. With a local model
  nothing leaves your machine.
- Moving code can't fix everything. If one function is 2,000 lines long, Seams shows you a map of what's inside it and
  leaves it alone.
- There's no npm build for Intel Macs or Alpine Linux yet.

Want to read the code? Run `seams explain` in it, or open
[docs/explain.json](https://github.com/BlaiseLabs/codeseams/blob/main/docs/explain.json), which is what that command says
about Seams.

Every command and exit code is in [docs/COMMANDS.md](https://github.com/BlaiseLabs/codeseams/blob/main/docs/COMMANDS.md).
If something breaks or a split comes out strange, please
[open an issue](https://github.com/BlaiseLabs/codeseams/issues). The file it struggled with is the most useful thing you
can send.

MIT license.
