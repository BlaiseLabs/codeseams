# codeseams-moves

## Purpose

Move Python and JavaScript definitions to other files and fix every import.

## Install

It comes with `codeseams`, so if you have that you have this. To get only this part, install it from the repository.

```
pip install "codeseams-moves @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-moves"
```

It needs `codeseams-js-files`, `libcst>=1.1`, `tomli>=2.0; python_version < '3.11'`.

## What it offers

- `codeseams.moves.move_files` gives `Blocker`, `MoveError`, `dotted`
- `codeseams.moves.move_js` gives `js_suffix`
- `codeseams.moves.move_paths` gives `canonical_name`, `from_spelling`, `module_names`, `path_parts`, `relative_spelling`, `renamed`, `resolve`, `source_root`
- `codeseams.moves.move_python` gives `Move`, `move`
- `codeseams.moves.move_text` gives `insert_imports`, `is_import`
