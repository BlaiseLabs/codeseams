# js_move fixture

`before/` is a small TypeScript shop with every import form the JS mover must rewrite. `src/report.ts` imports
through the `@/*` alias from `tsconfig.json` with a list on several lines, `src/cli.ts` uses `.js` specifiers for
`.ts` files and an `import type`, and `src/index.ts` is a barrel with `export *` and `export { x } from`.
`src/text.ts` uses CRLF line endings. `src/catalog.ts` holds a doc comment, a comment after a statement, an
interface, a type alias, a private helper and a class. `seams.plan.toml` is the plan. The proof's test command,
`node typecheck.mjs`, type-checks the shop with the ts-morph module that `SEAMS_TS_MORPH` names, so a wrong import
or a lost export fails it. `expected/` is the tree `seams apply` must give, byte for byte.
