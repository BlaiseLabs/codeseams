"""Keep pytest out of the fixture trees, which hold their own tests for the moved code."""

collect_ignore_glob = ["before/*", "expected/*"]
