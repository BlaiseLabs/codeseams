# js_plan fixture

A small JavaScript and TypeScript project for `seams plan`. It has every kind of top-level definition a plan
places, and every kind of import and re-export a plan leaves out. `expected_definitions.txt` lists the
definitions a plan must place, one `path::name` per line.

- `src/money/format.ts` has a function, a constant, a type alias, an interface and an enum.
- `src/money/index.ts` and `src/index.ts` are barrel files. They only re-export, so they define nothing.
- `src/cart.ts` imports with a `.js` specifier, a namespace import and a tsconfig alias (`@/log`). It holds a
  class, function overloads, destructured constants, a namespace, an ambient function and a default export. Its
  `price` constant only renames an import, so it is left out.
- `src/widgets/Button.tsx` is a component that imports through the `src/index.ts` barrel.
- `legacy/` is CommonJS. `strings.js` defines `exports.upper` and `module.exports.lower`, `report.js` uses them
  through `require` and exports with `module.exports = { report }`, and `greet.cjs` is a `module.exports = function`.
- `src/types.d.ts` (declarations), `vite.config.ts` (loaded by path) and `src/cart.test.ts` (a test) stay out.
