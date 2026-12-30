/** Read what `seams packages` needs from JavaScript and TypeScript files: imports at any depth, exports and code lines. */
import { builtinModules } from "node:module";
import { ts } from "ts-morph";
import { leadingComments, scriptKind } from "./structure.mjs";

const K = ts.SyntaxKind;

/** Read each `{path, text}` file, and list Node's built-in modules so Seams can tell them from packages. */
export function readPackageFacts(files) {
  return { files: files.map(readFile), builtins: [...builtinModules] };
}

function readFile({ path, text }) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, scriptKind(path));
  const problems = source.parseDiagnostics ?? [];
  if (problems.length > 0) {
    return { path, error: ts.flattenDiagnosticMessageText(problems[0].messageText, " ") };
  }
  const imports = [];
  const bindings = new Map();
  const visit = (node) => {
    readImport(node, imports, bindings);
    ts.forEachChild(node, visit);
  };
  visit(source);
  readBindingUses(source, bindings);
  return {
    path,
    lines: codeLines(source),
    comments: leadingComments(text),
    imports: imports.map(finish),
    exports: exportsOf(source),
  };
}

/** Record one import of any form. A binding to the whole module learns its used members later. */
function readImport(node, imports, bindings) {
  if (ts.isImportDeclaration(node)) {
    esImport(node, imports, bindings);
  } else if (ts.isExportDeclaration(node) && node.moduleSpecifier) {
    exportFrom(node, imports);
  } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    bind(stringText(node.moduleReference.expression), node.name, imports, bindings);
  } else if (ts.isCallExpression(node)) {
    callImport(node, imports, bindings);
  } else if (ts.isImportTypeNode(node)) {
    typeImport(node, imports);
  }
}

function esImport(node, imports, bindings) {
  const from = stringText(node.moduleSpecifier);
  const clause = node.importClause;
  if (from === null) {
    return;
  }
  if (!clause) {
    imports.push(entry(from, [], true));
    return;
  }
  const names = clause.name ? ["default"] : [];
  const named = clause.namedBindings;
  if (named && ts.isNamespaceImport(named)) {
    bind(from, named.name, imports, bindings);
  } else if (named) {
    named.elements.forEach((item) => names.push((item.propertyName ?? item.name).text));
  }
  if (names.length > 0 || !named || !ts.isNamespaceImport(named)) {
    imports.push(entry(from, names, names.length === 0));
  }
}

function exportFrom(node, imports) {
  const from = stringText(node.moduleSpecifier);
  const clause = node.exportClause;
  if (from === null) {
    return;
  }
  if (!clause) {
    imports.push({ ...entry(from, [], false), star: true });
  } else if (ts.isNamespaceExport(clause)) {
    imports.push(entry(from, [], true));
  } else {
    imports.push(entry(from, clause.elements.map((item) => (item.propertyName ?? item.name).text), false));
  }
}

/** Read `require("m")` and `import("m")` with a string, and what the code takes from them. */
function callImport(node, imports, bindings) {
  const from = calledModule(node);
  if (from === null) {
    return;
  }
  let holder = node.parent;
  while (holder && (ts.isAwaitExpression(holder) || ts.isParenthesizedExpression(holder))) {
    holder = holder.parent;
  }
  if (holder && ts.isVariableDeclaration(holder) && ts.isIdentifier(holder.name)) {
    bind(from, holder.name, imports, bindings);
  } else if (holder && ts.isVariableDeclaration(holder) && ts.isObjectBindingPattern(holder.name)) {
    const names = holder.name.elements.map((item) => (item.propertyName ?? item.name).getText());
    imports.push(entry(from, names, false));
  } else if (holder && ts.isPropertyAccessExpression(holder) && ts.isIdentifier(holder.name)) {
    imports.push(entry(from, [holder.name.text], false));
  } else {
    imports.push(entry(from, [], true));
  }
}

function calledModule(node) {
  const callee = node.expression;
  const isRequire = ts.isIdentifier(callee) && callee.text === "require";
  if (!isRequire && callee.kind !== K.ImportKeyword) {
    return null;
  }
  return node.arguments.length >= 1 ? stringText(node.arguments[0]) : null;
}

/** Read `import("m").Name` in a type, which takes Name, and `typeof import("m")`, which takes the whole module. */
function typeImport(node, imports) {
  const argument = node.argument;
  const from = ts.isLiteralTypeNode(argument) ? stringText(argument.literal) : null;
  if (from === null) {
    return;
  }
  let qualifier = node.qualifier;
  while (qualifier && ts.isQualifiedName(qualifier)) {
    qualifier = qualifier.left;
  }
  imports.push(qualifier ? entry(from, [qualifier.text], false) : entry(from, [], true));
}

function bind(from, name, imports, bindings) {
  if (from === null) {
    return;
  }
  const item = { ...entry(from, [], false), binding: true };
  imports.push(item);
  bindings.set(name.text, item);
}

function entry(from, names, whole) {
  return { from, names: new Set(names), whole, star: false };
}

/** A name bound to a whole module takes each `name.member` it is used with, or the whole module when used alone. */
function readBindingUses(source, bindings) {
  if (bindings.size === 0) {
    return;
  }
  const visit = (node) => {
    if (ts.isIdentifier(node) && bindings.has(node.text) && isReference(node)) {
      const item = bindings.get(node.text);
      const member = memberOf(node);
      if (member === null) {
        item.whole = true;
      } else {
        item.names.add(member);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
}

function memberOf(node) {
  const parent = node.parent;
  if (ts.isPropertyAccessExpression(parent) && parent.expression === node && ts.isIdentifier(parent.name)) {
    return parent.name.text;
  }
  if (ts.isQualifiedName(parent) && parent.left === node) {
    return parent.right.text;
  }
  return null;
}

function isReference(node) {
  const parent = node.parent;
  if (!parent || ts.isShorthandPropertyAssignment(parent)) {
    return true;
  }
  if (parent.name === node || parent.propertyName === node || parent.label === node) {
    return false;
  }
  return !(ts.isQualifiedName(parent) && parent.right === node);
}

/** A binding never used, or used as a whole, takes the whole module. */
function finish(item) {
  const names = [...item.names].sort();
  const whole = Boolean(item.whole || (item.binding && names.length === 0));
  return { from: item.from, names, whole, star: item.star };
}

/** Return the names a file exports, and the modules it re-exports with `export *`. */
function exportsOf(source) {
  const names = new Set();
  const stars = [];
  for (const statement of source.statements) {
    exportedBy(statement, names, stars);
  }
  return { names: [...names].sort(), stars };
}

function exportedBy(statement, names, stars) {
  if (ts.isExportDeclaration(statement)) {
    const from = statement.moduleSpecifier ? stringText(statement.moduleSpecifier) : null;
    const clause = statement.exportClause;
    if (!clause && from !== null) {
      stars.push(from);
    } else if (clause && ts.isNamespaceExport(clause)) {
      names.add(clause.name.text);
    } else if (clause) {
      clause.elements.forEach((item) => names.add(item.name.text));
    }
  } else if (ts.isExportAssignment(statement)) {
    names.add("default");
  } else if (ts.isExpressionStatement(statement)) {
    commonJsExports(statement.expression, names);
  } else {
    declaredExports(statement, names);
  }
}

function declaredExports(statement, names) {
  const modifiers = ts.canHaveModifiers(statement) ? ts.getModifiers(statement) ?? [] : [];
  if (!modifiers.some((modifier) => modifier.kind === K.ExportKeyword)) {
    return;
  }
  if (modifiers.some((modifier) => modifier.kind === K.DefaultKeyword)) {
    names.add("default");
  } else if (ts.isVariableStatement(statement)) {
    statement.declarationList.declarations.forEach((item) => bindingNames(item.name).forEach((n) => names.add(n)));
  } else if (statement.name && ts.isIdentifier(statement.name)) {
    names.add(statement.name.text);
  }
}

/** Read `exports.a = ...`, `module.exports.a = ...`, `module.exports = {a, b}` and `module.exports = x`. */
function commonJsExports(expression, names) {
  if (!ts.isBinaryExpression(expression) || expression.operatorToken.kind !== K.EqualsToken) {
    return;
  }
  const target = expression.left.getText();
  const match = /^(?:module\.)?exports\.([A-Za-z_$][\w$]*)$/.exec(target);
  if (match) {
    names.add(match[1]);
  } else if (target === "module.exports") {
    names.add("default");
    const value = expression.right;
    if (ts.isObjectLiteralExpression(value)) {
      value.properties.filter((item) => item.name && ts.isIdentifier(item.name)).forEach((item) => {
        names.add(item.name.text);
      });
    }
  }
}

function bindingNames(name) {
  if (ts.isIdentifier(name)) {
    return [name.text];
  }
  return name.elements.flatMap((element) => (ts.isOmittedExpression(element) ? [] : bindingNames(element.name)));
}

/** Count the lines that hold code. Blank lines and comments, JSDoc included, do not count. */
function codeLines(source) {
  const lines = new Set();
  const visit = (node) => {
    if (node.kind >= K.FirstJSDocNode && node.kind <= K.LastJSDocNode) {
      return;
    }
    const children = node.getChildren(source);
    if (children.length > 0) {
      children.forEach(visit);
      return;
    }
    const start = node.getStart(source);
    const end = node.getEnd();
    if (end <= start || (node.kind === K.JsxText && node.containsOnlyTriviaWhiteSpaces)) {
      return;
    }
    const first = source.getLineAndCharacterOfPosition(start).line;
    const last = source.getLineAndCharacterOfPosition(end).line;
    for (let line = first; line <= last; line += 1) {
      lines.add(line);
    }
  };
  visit(source);
  return lines.size;
}

function stringText(node) {
  return node && ts.isStringLiteralLike(node) ? node.text : null;
}
