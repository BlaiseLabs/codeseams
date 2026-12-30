/** Read what making a JavaScript or TypeScript package needs, and respell the imports of the files that move. */
import path from "node:path";
import { ts } from "ts-morph";
import { bindingsOf, checkParsed, hasModifier, MoveProblem, parse } from "./move_source.mjs";
import { makeResolver, rebase, spellRelative, styleOf } from "./resolve.mjs";

const K = ts.SyntaxKind;
const TYPE_DECLARATIONS = new Set([K.InterfaceDeclaration, K.TypeAliasDeclaration]);
const TEST_CALLS = new Set(["mock", "unmock", "doMock", "dontMock", "requireActual", "requireMock", "importActual",
  "importMock"]);

/**
 * Read each `{path, text}` file of the module: whether it is an ES module or CommonJS, the names it exports with
 * whether each one is only a type, and the names it defines at the top level. `known` lists every project file so
 * re-exports resolve, and `config` holds the tsconfig base folder and aliases.
 */
export function readPackageModule({ files = [], known = [], config = {} }) {
  const sources = new Map(files.map(({ path: file, text }) => [file, parse(file, text)]));
  const table = new ExportTable(sources, makeResolver(known, config));
  return {
    files: [...sources].map(([file, source]) => {
      const problems = source.parseDiagnostics ?? [];
      if (problems.length > 0) {
        return { path: file, error: ts.flattenDiagnosticMessageText(problems[0].messageText, " ") };
      }
      return { path: file, esm: isEsModule(source), commonjs: usesCommonJs(source),
        exports: [...table.of(file)].map(([name, type]) => ({ name, type })).sort(byName),
        defined: definedNames(source) };
    }),
  };
}

function byName(a, b) {
  return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
}

/** Say whether a file has ES module syntax: an import, an export or `export` on a definition. */
function isEsModule(source) {
  return source.statements.some((statement) => ts.isImportDeclaration(statement)
    || ts.isExportDeclaration(statement) || ts.isExportAssignment(statement)
    || hasModifier(statement, K.ExportKeyword));
}

/** Say whether a file assigns to `module.exports` or `exports.name` at its top level. */
function usesCommonJs(source) {
  return source.statements.some((statement) => ts.isExpressionStatement(statement)
    && ts.isBinaryExpression(statement.expression) && statement.expression.operatorToken.kind === K.EqualsToken
    && /^(?:module\.exports|exports)\b/.test(statement.expression.left.getText(source)));
}

/** Return the top-level names a file defines, the same way the proof finds a definition's statements. */
function definedNames(source) {
  const names = new Set();
  for (const statement of source.statements) {
    bindingsOf(statement).filter((binding) => binding.kind !== "import").forEach((binding) => names.add(binding.local));
  }
  return [...names].sort();
}

/** Work out every name a file exports and whether it is only a type, following re-exports among the files read. */
class ExportTable {
  constructor(sources, resolver) {
    this.sources = sources;
    this.resolver = resolver;
    this.done = new Map();
  }

  of(file) {
    if (this.done.has(file)) {
      return this.done.get(file);
    }
    const names = new Map();
    this.done.set(file, names);
    const source = this.sources.get(file);
    if (source && (source.parseDiagnostics ?? []).length === 0) {
      source.statements.forEach((statement) => this.read(file, source, statement, names));
    }
    return names;
  }

  read(file, source, statement, names) {
    if (ts.isExportDeclaration(statement)) {
      this.exportList(file, source, statement, names);
    } else if (ts.isExportAssignment(statement) && !statement.isExportEquals) {
      names.set("default", false);
    } else if (hasModifier(statement, K.ExportKeyword)) {
      const type = TYPE_DECLARATIONS.has(statement.kind);
      if (hasModifier(statement, K.DefaultKeyword)) {
        names.set("default", type);
      } else {
        bindingsOf(statement).forEach((binding) => names.set(binding.local, type));
      }
    }
  }

  exportList(file, source, statement, names) {
    const from = statement.moduleSpecifier ? this.target(file, statement.moduleSpecifier.text) : null;
    const clause = statement.exportClause;
    if (!clause) {
      this.star(from, names);
    } else if (ts.isNamespaceExport(clause)) {
      names.set(clause.name.text, statement.isTypeOnly);
    } else {
      clause.elements.forEach((item) => this.listed(file, source, statement, item, from, names));
    }
  }

  /** `export * from` passes on every name but default, unless the file exports that name itself. */
  star(from, names) {
    for (const [name, type] of from ? this.of(from) : []) {
      if (name !== "default" && !names.has(name)) {
        names.set(name, type);
      }
    }
  }

  listed(file, source, statement, item, from, names) {
    const inner = (item.propertyName ?? item.name).text;
    const type = statement.isTypeOnly || item.isTypeOnly
      || (from ? this.of(from).get(inner) === true : this.localType(file, source, inner));
    names.set(item.name.text, Boolean(type));
  }

  /** Say whether a name a file exports with `export { name }` is only a type there. */
  localType(file, source, name) {
    for (const statement of source.statements) {
      for (const binding of bindingsOf(statement)) {
        if (binding.local !== name) {
          continue;
        }
        if (binding.kind !== "import") {
          return TYPE_DECLARATIONS.has(statement.kind);
        }
        const from = binding.spec ? this.target(file, binding.spec) : null;
        return Boolean(binding.typeOnly || (from && binding.imported && this.of(from).get(binding.imported)));
      }
    }
    return false;
  }

  target(file, specifier) {
    return this.resolver.resolve(file, specifier)?.file ?? null;
  }
}

/**
 * Return the text of each moved file at its new path. `moved` maps old paths to new ones. A relative import that
 * leaves the module is rebased so it names the same file from the new place. An alias that names a file of the
 * module becomes a relative import, since the alias does not reach into the package. Every other byte stays.
 */
export function rewritePackage({ files = [], known = [], config = {}, moved = {}, unit = "" }) {
  const resolver = makeResolver(known, config);
  const result = {};
  try {
    for (const { path: file, text } of files) {
      const source = parse(file, text);
      checkParsed(file, source);
      const edits = specifiers(source).map((literal) => edit(resolver, file, literal, moved, unit)).filter(Boolean);
      result[moved[file]] = applied(text, edits);
    }
  } catch (error) {
    if (error instanceof MoveProblem) {
      return { problem: error.message };
    }
    throw error;
  }
  return { files: result };
}

function edit(resolver, file, literal, moved, unit) {
  const specifier = literal.text;
  const target = moved[file];
  let spelled = null;
  if (specifier.startsWith(".")) {
    const written = path.posix.normalize(path.posix.join(path.posix.dirname(file), specifier));
    spelled = inside(written, unit, resolver, file, specifier) ? null : rebase(specifier, file, target);
  } else {
    const found = resolver.resolve(file, specifier);
    if (found && moved[found.file]) {
      spelled = spellRelative(target, moved[found.file], styleOf(found.written, found.file));
    }
  }
  return spelled && spelled !== specifier ? { start: literal.getStart() + 1, end: literal.getEnd() - 1, spelled } : null;
}

/** Say whether a relative path stays inside the module, so it still works once the whole module moves. */
function inside(written, unit, resolver, file, specifier) {
  if (written === unit || written.startsWith(`${unit}/`)) {
    return true;
  }
  return resolver.resolve(file, specifier)?.file === unit;
}

function applied(text, edits) {
  let result = text;
  for (const item of [...edits].sort((a, b) => b.start - a.start)) {
    result = result.slice(0, item.start) + item.spelled + result.slice(item.end);
  }
  return result;
}

/** Return every string that names a module: imports, re-exports, require, import(), import types and test mocks. */
function specifiers(source) {
  const found = [];
  const visit = (node) => {
    const literal = specifierOf(node);
    if (literal && ts.isStringLiteralLike(literal)) {
      found.push(literal);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

function specifierOf(node) {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    return node.moduleSpecifier;
  }
  if (ts.isExternalModuleReference(node)) {
    return node.expression;
  }
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
    return node.argument.literal;
  }
  if (ts.isCallExpression(node) && node.arguments.length > 0 && loadsModule(node.expression)) {
    return node.arguments[0];
  }
  return null;
}

function loadsModule(callee) {
  if (callee.kind === K.ImportKeyword || (ts.isIdentifier(callee) && callee.text === "require")) {
    return true;
  }
  return ts.isPropertyAccessExpression(callee) && ts.isIdentifier(callee.expression)
    && ["jest", "vi"].includes(callee.expression.text) && TEST_CALLS.has(callee.name.text);
}
