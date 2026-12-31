# Building Seams

Notes for anyone working on the code, person or agent. The README covers what Seams does and `docs/COMMANDS.md` has every
command and exit code.

## Layout and tools
- Python 3.10 or newer, tests in `tests/`, build backend hatchling, console script `seams`.
- The main package is `src/codeseams/`, sorted into folders by what they are for. Five parts are packages of their own in
  `packages/`. The main package carries them, so there is one release and one install. Their import names start with
  `codeseams.` like everything else.
- A part in `packages/` may use the standard library, what its own `pyproject.toml` lists and the parts it names there. It never
  imports the main package. `tests/test_parts.py` checks that.
- Run `seams explain` for a tour.
- Set up with `python -m venv .venv`, `.venv/bin/pip install -e . pytest ruff` (again after a new part) and `npm ci --prefix js`. Then run
  `.venv/bin/python -m pytest -q` and `.venv/bin/ruff check .`.
- Standard library first. The core never imports a model vendor's SDK (no openai, anthropic, google, ollama
  packages). Providers speak HTTP with `urllib.request`.
- Tests never call a real model or the network. Use the recorded or fake model.
- Keep functions short (cognitive complexity 15 or less, 40 lines or less) and give every module a one-line docstring
  saying what it is for. Seams will check itself with these rules.

## One language is enough
- A Python repo never needs Node, and a JavaScript or TypeScript repo never needs Python on the machine. Start Node
  only when the repo holds JS or TS files. The npm package carries the Python core inside one executable.
- Building the npm packages needs uv and nothing else. Run `python scripts/build_npm.py`.

## Words people see
- Plain words, short sentences, no colons inside sentences, no em dashes.
- Say what a newcomer would go through ("reads about 2,000 lines to find it"), not jargon.
- Exit codes. 0 clean, 1 problems found, 2 broken config or tool, 3 stopped at the `--max-cost` cap.
