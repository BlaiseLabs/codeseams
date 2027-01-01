# codeseams-split

## Purpose

Split one big file into smaller ones, saying first why it can or cannot be done.

## Install

It comes with `codeseams`, so if you have that you have this. To get only this part, install it from the repository.

```
pip install "codeseams-split @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-split"
```

It needs `codeseams-js-files`.

## What it offers

- `codeseams.split.blockers` gives `analyse`, `code_root`
- `codeseams.split.class_check` gives `ClassCheckFailed`
- `codeseams.split.force` gives `force_levels`
- `codeseams.split.js_reasons` gives `FORCE`
- `codeseams.split.js_report` gives `js_analyse`
- `codeseams.split.js_split` gives `check_pieces`, `js_propose`
- `codeseams.split.link` gives `fetch`, `read_link`
- `codeseams.split.loose` gives `loose_prompt`, `split_loose`
- `codeseams.split.pieces` gives `move_pieces`
- `codeseams.split.python_split` gives `import_alone`, `split_all`
- `codeseams.split.reasons` gives `SplitRefused`
- `codeseams.split.report` gives `show`
- `codeseams.split.shared_pieces` gives `lower_shared`
- `codeseams.split.test_guard` gives `changed_tests`
- `codeseams.split.tests_guess` gives `guess_tests`, `project_python`
