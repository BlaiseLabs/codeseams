/** Find references a JavaScript or TypeScript move cannot rewrite, such as dynamic imports and paths in strings. */
import { ts } from "ts-morph";
import { MoveProblem, isRequire, lineOf } from "./move_source.mjs";

const K = ts.SyntaxKind;
const CHECKED_HINT = "If it never loads this project's own code, list the file in runtime_imports_checked in "
  + "seams.toml.";

/**
 * Stop at the first reference in a file that no import rewrite can follow. `moved` maps each source file to the
 * names leaving it. A file in `checked` may load modules by a name known only when it runs.
 */
export function guardFile(path, source, resolver, moved, checked) {
  const spaces = namespaces(path, source, resolver, moved);
  const visit = (node) => {
    const problem = callProblem(path, source, node, resolver, moved, checked)
      ?? stringProblem(path, source, node, resolver, moved)
      ?? accessProblem(path, source, node, spaces, moved);
    if (problem) {
      throw new MoveProblem(problem);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
}

function where(path, source, node) {
  return `${path} line ${lineOf(source, node.getStart(source))}`;
}

function literal(node) {
  return node && ts.isStringLiteralLike(node) ? node.text : null;
}

function callProblem(path, source, node, resolver, moved, checked) {
  if (!ts.isCallExpression(node)) {
    return null;
  }
  const dynamic = node.expression.kind === K.ImportKeyword;
  if (!dynamic && !isRequire(node)) {
    return null;
  }
  const how = dynamic ? "import()" : "require()";
  const value = literal(node.arguments[0]);
  if (value === null) {
    return checked.has(path) ? null
      : `${where(path, source, node)} imports a module by a name known only when it runs. ${CHECKED_HINT}`;
  }
  const found = resolver.resolve(path, value);
  if (found && moved.has(found.file)) {
    return `${where(path, source, node)} loads ${found.file} with ${how}, which the mover does not rewrite.`;
  }
  return null;
}

/** A path to a source file in a plain string, such as a test mock, would keep pointing at the old place. */
function stringProblem(path, source, node, resolver, moved) {
  if (!ts.isStringLiteralLike(node) || isSpecifier(node)) {
    return null;
  }
  const value = node.text;
  if (!value.startsWith(".") && !value.includes("/")) {
    return null;
  }
  const found = resolver.resolve(path, value);
  if (found && moved.has(found.file)) {
    return `${where(path, source, node)} names ${found.file} in the string ${JSON.stringify(value)}, which the `
      + "mover does not rewrite.";
  }
  return null;
}

function isSpecifier(node) {
  const parent = node.parent;
  if (!parent) {
    return false;
  }
  if ((ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent)) && parent.moduleSpecifier === node) {
    return true;
  }
  if (ts.isCallExpression(parent) && (parent.expression.kind === K.ImportKeyword || isRequire(parent))) {
    return true;
  }
  return ts.isExternalModuleReference(parent) || ts.isLiteralTypeNode(parent) || ts.isModuleDeclaration(parent);
}

/** Map local names that hold a source file's whole module to that file. */
function namespaces(path, source, resolver, moved) {
  const result = new Map();
  const note = (name, specifier) => {
    const found = specifier === null ? null : resolver.resolve(path, specifier);
    if (found && moved.has(found.file)) {
      result.set(name, found.file);
    }
  };
  for (const statement of source.statements) {
    const clause = ts.isImportDeclaration(statement) ? statement.importClause : null;
    if (clause?.namedBindings && ts.isNamespaceImport(clause.namedBindings)) {
      note(clause.namedBindings.name.text, literal(statement.moduleSpecifier));
    } else if (ts.isImportEqualsDeclaration(statement) && ts.isExternalModuleReference(statement.moduleReference)) {
      note(statement.name.text, literal(statement.moduleReference.expression));
    }
  }
  return result;
}

function accessProblem(path, source, node, spaces, moved) {
  if (ts.isElementAccessExpression(node) && ts.isIdentifier(node.expression) && spaces.has(node.expression.text)) {
    const file = spaces.get(node.expression.text);
    const value = literal(node.argumentExpression);
    if (value === null) {
      return `${where(path, source, node)} reads a name from ${file} that is known only when it runs.`;
    }
    return moved.get(file).has(value)
      ? `${where(path, source, node)} names ${value} in a string next to its old module ${file}.` : null;
  }
  if (ts.isCallExpression(node)) {
    const files = node.arguments.filter((item) => ts.isIdentifier(item) && spaces.has(item.text))
      .map((item) => spaces.get(item.text));
    const hit = node.arguments.map(literal).find((value) => value !== null
      && files.some((file) => moved.get(file).has(value)));
    return hit ? `${where(path, source, node)} names ${hit} in a string next to its old module.` : null;
  }
  return null;
}
