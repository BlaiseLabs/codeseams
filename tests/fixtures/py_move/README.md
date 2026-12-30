# py_move fixture

`before/` is a small store package with every import form the mover must rewrite: `from x import y`,
`from x import y as z`, `import x.y`, relative imports, a module object import, a star import, `__init__.py`
re-exports and `__all__`. `src/store/text.py` uses CRLF line endings. `seams.plan.toml` is the plan.
`expected/` is the tree `seams apply` must give, byte for byte.
