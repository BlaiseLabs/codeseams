# js_move_plain fixture

`before/` is a small JavaScript till with no `tsconfig.json` or `jsconfig.json`. Its imports are relative with the
`.js` extension Node needs, and `lib/report.js` uses single quotes and no semicolons. `lib/index.js` is a barrel with
`export *`, `export { x } from` and a renamed re-export. `lib/till.js` has a private helper the moved code still
uses, so it gets `export`. The proof runs `node --test` and the output command `node main.js`. `seams.plan.toml` is
the plan, and `expected/` is the tree `seams apply` must give, byte for byte.
