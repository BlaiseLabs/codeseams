/** Read what the proof of a JavaScript or TypeScript move compares: definition trees, exports and load-time imports. */
import { ts } from "ts-morph";
import { MOVED_NOTE, bindingsOf, isDefault, isExported, isRequire, parse } from "./move_source.mjs";
import { readPlanFacts } from "./plan.mjs";

const K = ts.SyntaxKind;
const DECLARATION_FLAGS = ts.NodeFlags.Let | ts.NodeFlags.Const | ts.NodeFlags.Using;
const FUNCTION_LIKE = new Set([
  K.FunctionDeclaration, K.FunctionExpression, K.ArrowFunction, K.MethodDeclaration, K.Constructor,
  K.GetAccessor, K.SetAccessor,
]);

/**
 * Read each `{path, text}` file: its plan facts, the names it exports, the specifiers it loads when it loads, and
 * the syntax tree of each definition `names[path]` lists. A file the parser rejects comes back with its error.
 */
export function readProofFacts(files, names = {}) {
  const facts = new Map(readPlanFacts(files).files.map((item) => [item.path, item]));
  return {
    files: files.map(({ path, text }) => {
      const item = facts.get(path);
      if (item.error) {
        return item;
      }
      const source = parse(path, text);
      return { ...item, exported: exportedNames(source), runtime: runtimeImports(source),
        trees: treesOf(source, new Set(names[path] ?? [])) };
    }),
  };
}

/** Return every name a file exports, `default` included, from definitions, lists and re-exports. */
function exportedNames(source) {
  const result = new Set();
  for (const statement of source.statements) {
    if (isExported(statement)) {
      if (isDefault(statement)) {
        result.add("default");
      } else {
        bindingsOf(statement).forEach((binding) => result.add(binding.local));
      }
    } else if (ts.isExportAssignment(statement) && !statement.isExportEquals) {
      result.add("default");
    } else if (ts.isExportDeclaration(statement) && statement.exportClause) {
      const clause = statement.exportClause;
      const listed = ts.isNamespaceExport(clause) ? [clause.name] : clause.elements.map((item) => item.name);
      listed.forEach((name) => result.add(name.text));
    }
  }
  return [...result].sort();
}

/**
 * Return the specifiers a file loads when it loads. Type-only imports and imports inside functions do not count, and
 * neither does the re-export a move left for old imports, just as Python's lazy re-export does not count.
 */
function runtimeImports(source) {
  const result = [];
  for (const statement of source.statements) {
    const specifier = leftForOldImports(source, statement) ? null : loadedBy(statement);
    if (specifier !== null) {
      result.push(specifier);
    }
    result.push(...topLevelRequires(statement));
  }
  return [...new Set(result)];
}

function leftForOldImports(source, statement) {
  const comments = ts.getLeadingCommentRanges(source.text, statement.pos) ?? [];
  const said = comments.some((item) => source.text.slice(item.pos, item.end) === MOVED_NOTE);
  return ts.isExportDeclaration(statement) && said;
}

function loadedBy(statement) {
  if (ts.isImportDeclaration(statement)) {
    const clause = statement.importClause;
    const typed = clause && (clause.isTypeOnly || (!clause.name && clause.namedBindings
      && ts.isNamedImports(clause.namedBindings) && clause.namedBindings.elements.length > 0
      && clause.namedBindings.elements.every((item) => item.isTypeOnly)));
    return typed ? null : textOf(statement.moduleSpecifier);
  }
  if (ts.isExportDeclaration(statement) && statement.moduleSpecifier) {
    const clause = statement.exportClause;
    const typed = statement.isTypeOnly || (clause && ts.isNamedExports(clause) && clause.elements.length > 0
      && clause.elements.every((item) => item.isTypeOnly));
    return typed ? null : textOf(statement.moduleSpecifier);
  }
  if (ts.isImportEqualsDeclaration(statement) && !statement.isTypeOnly
      && ts.isExternalModuleReference(statement.moduleReference)) {
    return textOf(statement.moduleReference.expression);
  }
  return null;
}

function topLevelRequires(statement) {
  const found = [];
  const visit = (node) => {
    if (FUNCTION_LIKE.has(node.kind)) {
      return;
    }
    if (isRequire(node) && node.arguments.length === 1 && textOf(node.arguments[0]) !== null) {
      found.push(textOf(node.arguments[0]));
    }
    ts.forEachChild(node, visit);
  };
  visit(statement);
  return found;
}

function textOf(node) {
  return node && ts.isStringLiteralLike(node) ? node.text : null;
}

/** Map each wanted name to the trees of the top-level statements that define it, in source order. */
function treesOf(source, wanted) {
  const result = {};
  for (const statement of source.statements) {
    for (const binding of bindingsOf(statement)) {
      if (binding.kind !== "import" && wanted.has(binding.local)) {
        (result[binding.local] ??= []).push(dump(statement, statement));
      }
    }
  }
  return result;
}

/**
 * Write a syntax tree as text with no comments, whitespace or positions. Names, strings, numbers and operators
 * count. The `export` and `default` keywords of the statement itself do not, since a move may add `export`.
 */
export function dump(node, top) {
  const kind = K[node.kind];
  if (typeof node.text === "string" && !ts.isSourceFile(node)) {
    return `${kind}:${JSON.stringify(node.text)}`;
  }
  const parts = [...facts(node)];
  ts.forEachChild(node, (child) => {
    const own = child.parent === top && (child.kind === K.ExportKeyword || child.kind === K.DefaultKeyword);
    if (!own) {
      parts.push(dump(child, top));
    }
  });
  return parts.length > 0 ? `${kind}(${parts.join(",")})` : kind;
}

/** Return what a node keeps outside its children, such as `let` or `const` and a unary operator. */
function facts(node) {
  const result = [];
  if (ts.isVariableDeclarationList(node)) {
    result.push(`flags=${node.flags & DECLARATION_FLAGS}`);
  }
  if (typeof node.operator === "number") {
    result.push(`operator=${node.operator}`);
  }
  if (ts.isHeritageClause(node)) {
    result.push(`token=${node.token}`);
  }
  if (ts.isMetaProperty(node)) {
    result.push(`keyword=${node.keywordToken}`);
  }
  return result;
}
