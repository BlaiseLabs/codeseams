"""Keep pytest out of the fixture tree, which holds its own tests for the moved code."""

collect_ignore_glob = ["before/*"]
