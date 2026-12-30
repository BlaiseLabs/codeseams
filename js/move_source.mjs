/** Read the files a JavaScript or TypeScript move touches: top-level bindings, the names code uses and statement ranges. */
import { ts } from "ts-morph";
import { scriptKind } from "./structure.mjs";

const K = ts.SyntaxKind;
const NAMED = new Set([
  K.FunctionDeclaration, K.ClassDeclaration, K.InterfaceDeclaration, K.TypeAliasDeclaration, K.EnumDeclaration,
  K.ModuleDeclaration,
]);
const TYPE_ONLY = new Set([K.InterfaceDeclaration, K.TypeAliasDeclaration]);
const JSX = new Set([K.JsxElement, K.JsxSelfClosingElement, K.JsxFragment]);

/** The comment above the re-export a move leaves in an old file so its old imports keep working. */
export const MOVED_NOTE = "// Names that moved to other modules. Old imports still find them here.";

/** The mover met code it cannot move or a reference it cannot rewrite. */
export class MoveProblem extends Error {}

export function parse(path, text) {
  return ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, scriptKind(path));
}

export function lineOf(source, position) {
  return source.getLineAndCharacterOfPosition(position).line + 1;
}

/** Stop when a file does not parse, since nothing in it can be read safely. */
export function checkParsed(path, source) {
  const problems = source.parseDiagnostics ?? [];
  if (problems.length > 0) {
    throw new MoveProblem(`${path} line ${lineOf(source, problems[0].start ?? 0)} cannot be parsed, so the mover `
      + "cannot read its imports.");
  }
}

/** Parse the source files into one program with no library, so names bind to what they refer to. */
export function bindSources(texts) {
  const files = new Map([...texts].map(([path, text]) => [`/${path}`, parse(`/${path}`, text)]));
  const host = {
    getSourceFile: (name) => files.get(name),
    fileExists: (name) => files.has(name),
    readFile: (name) => files.get(name)?.text,
    getDefaultLibFileName: () => "/lib.d.ts",
    writeFile: () => {},
    getCurrentDirectory: () => "/",
    getCanonicalFileName: (name) => name,
    useCaseSensitiveFileNames: () => true,
    getNewLine: () => "\n",
    getDirectories: () => [],
  };
  const options = { allowJs: true, noLib: true, noResolve: true, jsx: ts.JsxEmit.Preserve, types: [] };
  const program = ts.createProgram({ rootNames: [...files.keys()], options, host });
  return { checker: program.getTypeChecker(), file: (path) => files.get(`/${path}`) };
}

/** Return the top-level names a statement binds, with what kind of binding each one is. */
export function bindingsOf(statement) {
  if (ts.isImportDeclaration(statement)) {
    return importBindings(statement);
  }
  if (ts.isImportEqualsDeclaration(statement)) {
    const reference = statement.moduleReference;
    const spec = ts.isExternalModuleReference(reference) && ts.isStringLiteralLike(reference.expression)
      ? reference.expression.text : null;
    return [{ kind: spec === null ? "def" : "import", form: "equals", local: statement.name.text,
      name: statement.name, spec, typeOnly: statement.isTypeOnly, decl: statement }];
  }
  if (ts.isVariableStatement(statement)) {
    return statement.declarationList.declarations.flatMap((declaration) => bindingIdentifiers(declaration.name)
      .map((name) => ({ kind: isRequire(declaration.initializer) ? "require" : "def", local: name.text, name })));
  }
  if (NAMED.has(statement.kind) && statement.name && ts.isIdentifier(statement.name)) {
    return [{ kind: "def", local: statement.name.text, name: statement.name }];
  }
  return [];
}

function importBindings(decl) {
  const clause = decl.importClause;
  if (!clause || !ts.isStringLiteralLike(decl.moduleSpecifier)) {
    return [];
  }
  const base = { kind: "import", spec: decl.moduleSpecifier.text, decl };
  const result = clause.name ? [{ ...base, form: "default", local: clause.name.text, imported: "default",
    name: clause.name, typeOnly: clause.isTypeOnly, element: clause }] : [];
  const named = clause.namedBindings;
  if (named && ts.isNamespaceImport(named)) {
    result.push({ ...base, form: "namespace", local: named.name.text, imported: "*", name: named.name,
      typeOnly: clause.isTypeOnly, element: named });
  } else if (named) {
    named.elements.forEach((element) => result.push({ ...base, form: "named", local: element.name.text,
      imported: (element.propertyName ?? element.name).text, name: element.name,
      typeOnly: clause.isTypeOnly || element.isTypeOnly, element }));
  }
  return result;
}

export function bindingIdentifiers(name) {
  if (ts.isIdentifier(name)) {
    return [name];
  }
  return name.elements.flatMap((element) => (ts.isOmittedExpression(element) ? [] : bindingIdentifiers(element.name)));
}

export function isRequire(node) {
  return Boolean(node) && ts.isCallExpression(node) && ts.isIdentifier(node.expression)
    && node.expression.text === "require";
}

/** Return the symbol a name refers to, the same one for a definition and every read of it. */
export function symbolOf(checker, node) {
  const parent = node.parent;
  let symbol;
  if (parent && ts.isShorthandPropertyAssignment(parent) && parent.name === node) {
    symbol = checker.getShorthandAssignmentValueSymbol(parent);
  } else if (parent && ts.isExportSpecifier(parent) && !parent.parent.parent.moduleSpecifier
             && (parent.propertyName ?? parent.name) === node) {
    symbol = checker.getExportSpecifierLocalTargetSymbol(parent);
  } else {
    symbol = checker.getSymbolAtLocation(node);
  }
  if (!symbol) {
    return undefined;
  }
  return symbol.flags & ts.SymbolFlags.Alias ? symbol : checker.getExportSymbolOfSymbol(symbol);
}

/** Map each top-level binding's symbol to the binding, with the statement that makes it. */
export function topLevel(source, checker) {
  const result = new Map();
  for (const statement of source.statements) {
    for (const binding of bindingsOf(statement)) {
      const symbol = symbolOf(checker, binding.name);
      if (symbol && !result.has(symbol)) {
        result.set(symbol, { ...binding, statement });
      }
    }
  }
  return result;
}

/** Return each read of a top-level binding inside a node. JSX counts as a read of `React` when the file binds it. */
export function references(node, checker, bindings, react) {
  const found = [];
  const visit = (child) => {
    if (ts.isIdentifier(child)) {
      const symbol = symbolOf(checker, child);
      const binding = symbol ? bindings.get(symbol) : undefined;
      if (binding && !isDeclarationName(child, symbol)) {
        found.push({ id: child, binding });
      }
    } else if (JSX.has(child.kind) && react) {
      found.push({ id: child, binding: react });
    }
    ts.forEachChild(child, visit);
  };
  visit(node);
  return found;
}

function isDeclarationName(node, symbol) {
  const parent = node.parent;
  return Boolean(parent) && parent.name === node && (symbol.declarations ?? []).includes(parent);
}

export function hasJsx(node) {
  let found = false;
  const visit = (child) => {
    found = found || JSX.has(child.kind);
    if (!found) {
      ts.forEachChild(child, visit);
    }
  };
  visit(node);
  return found;
}

export function hasModifier(statement, kind) {
  const modifiers = ts.canHaveModifiers(statement) ? ts.getModifiers(statement) ?? [] : [];
  return modifiers.some((modifier) => modifier.kind === kind);
}

export const isExported = (statement) => hasModifier(statement, K.ExportKeyword);
export const isDefault = (statement) => hasModifier(statement, K.DefaultKeyword);
export const isTypeOnly = (statement) => TYPE_ONLY.has(statement.kind);
export const isImport = (statement) => ts.isImportDeclaration(statement) || ts.isImportEqualsDeclaration(statement);

/** Return the local names a file exports under their own name, by `export` on the definition or `export {a}`. */
export function exportedLocals(source) {
  const result = new Set();
  for (const statement of source.statements) {
    if (isExported(statement) && !isDefault(statement)) {
      bindingsOf(statement).forEach((binding) => result.add(binding.local));
    } else if (ts.isExportDeclaration(statement) && !statement.moduleSpecifier && statement.exportClause
               && ts.isNamedExports(statement.exportClause)) {
      statement.exportClause.elements.filter((item) => !item.propertyName || item.propertyName.text === item.name.text)
        .forEach((item) => result.add(item.name.text));
    }
  }
  return result;
}

/**
 * Return the range a statement takes with the comments that belong to it: the comment lines right above it and a
 * comment after it on its last line. The first statement takes only a doc comment, so a file's header stays.
 */
export function statementRange(source, statement, first) {
  const text = source.text;
  let start = statement.getStart(source);
  const comments = ts.getLeadingCommentRanges(text, statement.pos) ?? [];
  for (let index = comments.length - 1; index >= 0; index -= 1) {
    const comment = comments[index];
    const between = text.slice(comment.end, start);
    const attached = (between.match(/\n/g) ?? []).length <= 1;
    if (!attached || (first && !text.startsWith("/**", comment.pos))) {
      break;
    }
    start = comment.pos;
  }
  let end = statement.getEnd();
  for (const comment of ts.getTrailingCommentRanges(text, end) ?? []) {
    if (!text.slice(end, comment.pos).includes("\n")) {
      end = comment.end;
    }
  }
  return { start, end };
}

/** Return where code that comes before every other statement goes: after imports, or after directives. */
export function importPoint(source) {
  const statements = source.statements;
  const imports = statements.filter(isImport);
  if (imports.length > 0) {
    const last = imports[imports.length - 1];
    return { position: statementRange(source, last, false).end, after: true };
  }
  const directives = [];
  for (const statement of statements) {
    if (!ts.isExpressionStatement(statement) || !ts.isStringLiteral(statement.expression)) {
      break;
    }
    directives.push(statement);
  }
  if (directives.length > 0) {
    return { position: statementRange(source, directives[directives.length - 1], false).end, after: true };
  }
  const first = statements[0];
  return first ? { position: lineStart(source.text, statementRange(source, first, true).start), after: false }
    : { position: source.text.length, after: true };
}

export function lineStart(text, position) {
  const found = text.lastIndexOf("\n", position - 1);
  return found + 1;
}

export function newlineOf(text) {
  return text.includes("\r\n") ? "\r\n" : "\n";
}

/** Return the quote and the semicolon a file's imports use, defaulting to double quotes and semicolons. */
export function importStyle(source) {
  const first = source.statements.find((statement) => (ts.isImportDeclaration(statement)
    || (ts.isExportDeclaration(statement) && statement.moduleSpecifier)));
  if (!first) {
    return null;
  }
  const quote = first.moduleSpecifier.getText(source)[0] === "'" ? "'" : '"';
  return { quote, semicolon: first.getText(source).trimEnd().endsWith(";") };
}
