# codeseams-js-files

## Purpose

Read JavaScript and TypeScript through Node, and find the file an import names.

## Install

It comes with `codeseams`, so if you have that you have this. To get only this part, install it from the repository.

```
pip install "codeseams-js-files @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-js-files"
```

It needs only the standard library.

## What it offers

- `codeseams.js_files.js_helper` gives `HelperError`, `NodeMissing`, `find_node`, `run_helper`
- `codeseams.js_files.js_paths` gives `SpecifierResolver`, `alias_settings`
