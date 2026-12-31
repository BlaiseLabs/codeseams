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
