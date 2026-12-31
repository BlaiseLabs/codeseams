# Packages

What each package in this repository is for, so you know which one to open. Seams writes this file from the code with `seams packages --write-map` and each time `seams apply --package` makes a package. Edit the Use and When to use lines by hand and Seams keeps them. It rewrites the other lines from the code.

## codeseams-js-files

Use: Read JavaScript and TypeScript through Node, and find the file an import names.
When to use: Reach for it when you need what its README describes.
Workspace: uv
Folder: packages/codeseams-js-files
Entry: packages/codeseams-js-files/src/codeseams/js_files/__init__.py
Public names: none
Dependencies: none

## codeseams-models

Use: Load model providers and check JSON model answers.
When to use: Reach for it when you need what its README describes.
Workspace: uv
Folder: packages/codeseams-models
Entry: packages/codeseams-models/src/codeseams/model_rules/__init__.py
Public names: none
Dependencies: `tomli>=2.0; python_version < '3.11'`

## codeseams-moves

Use: Move Python and JavaScript definitions to other files and fix every import.
When to use: Reach for it when you need what its README describes.
Workspace: uv
Folder: packages/codeseams-moves
Entry: packages/codeseams-moves/src/codeseams/moves/__init__.py
Public names: none
Dependencies: `codeseams-js-files @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-js-files`, `libcst>=1.1`, `tomli>=2.0; python_version < '3.11'`

## codeseams-package-map

Use: Keep PACKAGES.md, the written list of a project's packages, true to the code.
When to use: Reach for it when you need what its README describes.
Workspace: uv
Folder: packages/codeseams-package-map
Entry: packages/codeseams-package-map/src/codeseams/package_map/__init__.py
Public names: none
Dependencies: `tomli>=2.0; python_version < '3.11'`

## codeseams-split

Use: Split one big file into smaller ones, saying first why it can or cannot be done.
When to use: Reach for it when you need what its README describes.
Workspace: uv
Folder: packages/codeseams-split
Entry: packages/codeseams-split/src/codeseams/split/__init__.py
Public names: none
Dependencies: `codeseams-js-files @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-js-files`
