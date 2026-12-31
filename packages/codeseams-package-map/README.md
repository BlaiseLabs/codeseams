# codeseams-package-map

## Purpose

Keep PACKAGES.md, the written list of a project's packages, true to the code.

## Install

It comes with `codeseams`, so if you have that you have this. To get only this part, install it from the repository.

```
pip install "codeseams-package-map @ git+https://github.com/BlaiseLabs/codeseams#subdirectory=packages/codeseams-package-map"
```

It needs `tomli>=2.0; python_version < '3.11'`.

## What it offers

- `codeseams.package_map.package_map` gives `PackageMapError`
- `codeseams.package_map.package_map_check` gives `check_map`, `render_check`
- `codeseams.package_map.package_map_file` gives `MAP_FILE`, `map_entries`, `render_map`, `write_map`
- `codeseams.package_map.package_text` gives `NO_DESCRIPTION`, `code_lines`, `comment_use`, `model_use`, `written_use`
- `codeseams.package_map.purpose` gives `comments_have_purpose`, `docstring_has_purpose`, `purpose_comment`
- `codeseams.package_map.workspace_toml` gives `WorkspaceError`, `add_member`, `normalize`, `read`, `requirement_name`
