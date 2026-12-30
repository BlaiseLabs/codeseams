/** Find the statements a move takes out of one source file and the top-level names the moved and the left code read. */
import {
  MoveProblem, bindingsOf, checkParsed, isDefault, isImport, lineOf, references, topLevel,
} from "./move_source.mjs";

/**
 * Read one source file of a move. `inner` holds each read inside the moved statements of a top-level binding, and
 * `outer` each read in the code that stays, leaving imports out.
 */
export function analyzeSource(path, bound, names) {
  const source = bound.file(path);
  checkParsed(path, source);
  const bindings = topLevel(source, bound.checker);
  const react = [...bindings.values()].find((binding) => binding.kind === "import" && binding.local === "React");
  const statements = movedStatements(path, source, names);
  const movedSet = new Set(statements);
  const read = (statement) => references(statement, bound.checker, bindings, react);
  const inner = statements.flatMap(read);
  const outer = source.statements.filter((statement) => !movedSet.has(statement) && !isImport(statement)).flatMap(read);
  return {
    path, source, statements, movedSet, inner, outer,
    innerNames: new Set(inner.map(({ binding }) => binding.name)),
    outerNames: new Set(outer.map(({ binding }) => binding.name)),
  };
}

/** Return the top-level statements that define the moved names, stopping on any the mover cannot carry. */
function movedStatements(path, source, names) {
  const found = new Set();
  const result = [];
  for (const statement of source.statements) {
    const bindings = bindingsOf(statement).filter((binding) => binding.kind !== "import");
    const hits = bindings.map((binding) => binding.local).filter((name) => names.has(name));
    if (hits.length === 0) {
      continue;
    }
    checkStatement(path, source, statement, bindings, hits, names);
    hits.forEach((name) => found.add(name));
    result.push(statement);
  }
  const missing = [...names].filter((name) => !found.has(name)).sort();
  if (missing.length > 0) {
    throw new MoveProblem(missingText(path, source, missing[0]));
  }
  return result;
}

function checkStatement(path, source, statement, bindings, hits, names) {
  const line = lineOf(source, statement.getStart(source));
  const rest = bindings.map((binding) => binding.local).filter((name) => !names.has(name));
  if (rest.length > 0) {
    throw new MoveProblem(`${path} line ${line} binds ${hits[0]} and ${rest[0]} in one statement, but the plan puts `
      + "them in different modules.");
  }
  if (isDefault(statement)) {
    throw new MoveProblem(`${path} line ${line} makes ${hits[0]} the file's default export, and the mover does not `
      + "move a default export yet.");
  }
  if (bindings.some((binding) => binding.kind === "require")) {
    throw new MoveProblem(`${path} line ${line} binds ${hits[0]} with require(). The mover does not move CommonJS `
      + "code yet.");
  }
}

function missingText(path, source, name) {
  if (name === "default") {
    return `${path} has a default export in the plan, and the mover does not move a default export yet.`;
  }
  const escaped = name.replace(/\$/g, "\\$");
  if (new RegExp(`(^|[^\\w$.])(module\\.)?exports\\.${escaped}\\s*=`, "m").test(source.text)) {
    return `${path} defines ${name} with CommonJS exports. The mover does not move CommonJS code yet.`;
  }
  return `${path} has no plain top-level definition of ${name}. A definition inside an if or try block cannot move.`;
}
