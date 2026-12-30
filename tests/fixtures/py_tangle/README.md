# py_tangle fixture

`before/` is shaped like the CultureScript run. One big file, `src/tangle/core.py`, whose groups call each other
both ways (parsing calls the emitters and the trait catalogue, and they call parsing back). With
`max_module_lines = 60`, graph communities alone split it into modules that import each other in a loop. It also
holds 1-line definitions (`PACKAGE_NAME`, `__version__`, `metadata.AUTHOR`) that should not get modules of their
own. `tests/` holds the behaviour the move must keep.
