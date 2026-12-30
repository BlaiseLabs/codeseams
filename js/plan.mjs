/** Read JavaScript and TypeScript top-level definitions, the names each one uses, and each file's imports and exports. */
import { ts } from "ts-morph";
import { scriptKind } from "./structure.mjs";

const K = ts.SyntaxKind;
const NAMED_DECLARATIONS = new Set([
  K.FunctionDeclaration,
  K.ClassDeclaration,
  K.InterfaceDeclaration,
  K.TypeAliasDeclaration,
  K.EnumDeclaration,
  K.ModuleDeclaration,
]);

/** Read each `{path, text}` file. A file the parser rejects comes back with an `error` and its line instead. */
export function readPlanFacts(files) {
  return { files: files.map(readFile) };
}

function readFile({ path, text }) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, scriptKind(path));
  const problems = source.parseDiagnostics ?? [];
  if (problems.length > 0) {
    const line = lineOf(source, problems[0].start ?? 0);
    return { path, error: ts.flattenDiagnosticMessageText(problems[0].messageText, " "), line };
  }
  const facts = { path, definitions: [], imports: [], exports: [] };
  const imported = new Map(source.statements.flatMap(importsOf).map((item) => [item.local, item]));
  for (const statement of source.statements) {
    readStatement(source, statement, imported, facts);
  }
  facts.definitions = mergeOverloads(facts.definitions);
  return facts;
}

function readStatement(source, statement, imported, facts) {
  if (ts.isVariableStatement(statement)) {
    facts.imports.push(...importsOf(statement));
    readVariables(source, statement, imported, facts);
  } else if (ts.isImportDeclaration(statement) || ts.isImportEqualsDeclaration(statement)) {
    facts.imports.push(...importsOf(statement));
  } else if (ts.isExportDeclaration(statement)) {
    facts.exports.push(...exportsOf(statement));
  } else if (ts.isExportAssignment(statement)) {
    readExportAssignment(source, statement, facts);
  } else if (NAMED_DECLARATIONS.has(statement.kind)) {
    readDeclaration(source, statement, facts);
  } else if (ts.isExpressionStatement(statement)) {
    readCommonJs(source, statement, facts);
  }
}

/** Return the names a statement imports: ES imports, `import x = require()` and `const ... = require()`. */
function importsOf(statement) {
  if (ts.isImportDeclaration(statement)) {
    return esImports(statement);
  }
  if (ts.isImportEqualsDeclaration(statement) && ts.isExternalModuleReference(statement.moduleReference)) {
    const from = stringText(statement.moduleReference.expression);
    return from === null ? [] : [{ local: statement.name.text, imported: "=", from }];
  }
  if (!ts.isVariableStatement(statement)) {
    return [];
  }
  return statement.declarationList.declarations.flatMap(requireImports);
}

function esImports(statement) {
  const clause = statement.importClause;
  const from = stringText(statement.moduleSpecifier);
  if (!clause || from === null) {
    return [];
  }
  const result = clause.name ? [{ local: clause.name.text, imported: "default", from }] : [];
  const bindings = clause.namedBindings;
  if (bindings && ts.isNamespaceImport(bindings)) {
    result.push({ local: bindings.name.text, imported: "*", from });
  } else if (bindings) {
    bindings.elements.forEach((item) => result.push({ local: item.name.text, imported: specifierName(item), from }));
  }
  return result;
}

/** Read `const x = require("m")`, `const {a, b: c} = require("m")` and `const a = require("m").a`. */
function requireImports(declaration) {
  const { initializer, name } = declaration;
  const from = requiredFrom(initializer);
  if (from !== null && ts.isIdentifier(name)) {
    return [{ local: name.text, imported: "=", from }];
  }
  if (from !== null && ts.isObjectBindingPattern(name)) {
    return name.elements.filter((item) => ts.isIdentifier(item.name)).map((item) => ({
      local: item.name.text, imported: (item.propertyName ?? item.name).getText(), from,
    }));
  }
  const member = initializer && ts.isPropertyAccessExpression(initializer) ? requiredFrom(initializer.expression) : null;
  if (member !== null && ts.isIdentifier(name)) {
    return [{ local: name.text, imported: initializer.name.text, from: member }];
  }
  return [];
}

function requiredFrom(node) {
  if (!node || !ts.isCallExpression(node) || !ts.isIdentifier(node.expression) || node.expression.text !== "require") {
    return null;
  }
  return node.arguments.length === 1 ? stringText(node.arguments[0]) : null;
}

/** Return `export {a as b}`, `export {a} from "m"`, `export * from "m"` and `export * as n from "m"`. */
function exportsOf(statement) {
  const from = statement.moduleSpecifier ? stringText(statement.moduleSpecifier) : null;
  const clause = statement.exportClause;
  if (!clause) {
    return from === null ? [] : [{ name: "*", imported: "*", from }];
  }
  if (ts.isNamespaceExport(clause)) {
    return from === null ? [] : [{ name: clause.name.text, imported: "*", from }];
  }
  return clause.elements.map((item) => (from === null
    ? { name: item.name.text, local: specifierName(item) }
    : { name: item.name.text, imported: specifierName(item), from }));
}

function readExportAssignment(source, statement, facts) {
  const expression = statement.expression;
  if (ts.isIdentifier(expression)) {
    facts.exports.push({ name: "default", local: expression.text });
  } else {
    facts.definitions.push(definition(source, "default", statement, expression));
  }
}

function readDeclaration(source, statement, facts) {
  if (ts.isModuleDeclaration(statement) && !ts.isIdentifier(statement.name)) {
    return;
  }
  const name = statement.name ? statement.name.text : "default";
  const item = definition(source, name, statement, statement);
  item.signature = ts.isFunctionDeclaration(statement) && !statement.body;
  facts.definitions.push(item);
  const modifiers = ts.canHaveModifiers(statement) ? ts.getModifiers(statement) ?? [] : [];
  if (name !== "default" && modifiers.some((modifier) => modifier.kind === K.DefaultKeyword)) {
    facts.exports.push({ name: "default", local: name });
  }
}

/** Each name a top-level variable binds is a definition, unless the value is only an imported name. */
function readVariables(source, statement, imported, facts) {
  for (const declaration of statement.declarationList.declarations) {
    if (requireImports(declaration).length > 0) {
      continue;
    }
    if (isAlias(declaration.initializer, imported)) {
      facts.imports.push(...aliasImports(declaration, imported));
      continue;
    }
    for (const name of bindingNames(declaration.name)) {
      facts.definitions.push(definition(source, name, statement, declaration));
    }
  }
}

/** A rename such as `const price = formatPrice` or `const add = math.add` reads as an import of the same thing. */
function aliasImports({ name, initializer }, imported) {
  if (!ts.isIdentifier(name)) {
    return [];
  }
  if (ts.isIdentifier(initializer)) {
    const { imported: original, from } = imported.get(initializer.text);
    return [{ local: name.text, imported: original, from }];
  }
  const { imported: whole, from } = imported.get(initializer.expression.text);
  return whole === "*" || whole === "=" ? [{ local: name.text, imported: initializer.name.text, from }] : [];
}

function isAlias(initializer, imported) {
  if (!initializer) {
    return false;
  }
  if (ts.isIdentifier(initializer)) {
    return imported.has(initializer.text);
  }
  return ts.isPropertyAccessExpression(initializer) && ts.isIdentifier(initializer.expression)
    && imported.has(initializer.expression.text);
}

function bindingNames(name) {
  if (ts.isIdentifier(name)) {
    return [name.text];
  }
  return name.elements.flatMap((element) => (ts.isOmittedExpression(element) ? [] : bindingNames(element.name)));
}

/** Read `exports.a = ...`, `module.exports.a = ...` and `module.exports = ...`. */
function readCommonJs(source, statement, facts) {
  const expression = statement.expression;
  if (!ts.isBinaryExpression(expression) || expression.operatorToken.kind !== K.EqualsToken) {
    return;
  }
  const target = expression.left.getText(source);
  const value = expression.right;
  if (target === "module.exports") {
    readModuleExports(source, statement, value, facts);
    return;
  }
  const match = /^(?:module\.)?exports\.([A-Za-z_$][\w$]*)$/.exec(target);
  if (match) {
    readNamedExport(source, statement, match[1], value, facts);
  }
}

function readNamedExport(source, statement, name, value, facts) {
  const from = requiredFrom(value);
  if (ts.isIdentifier(value)) {
    facts.exports.push({ name, local: value.text });
  } else if (from !== null) {
    facts.exports.push({ name, imported: "*", from });
  } else {
    facts.definitions.push(definition(source, name, statement, value));
  }
}

function readModuleExports(source, statement, value, facts) {
  const from = requiredFrom(value);
  if (from !== null) {
    facts.exports.push({ name: "*", imported: "*", from });
  } else if (ts.isIdentifier(value)) {
    facts.exports.push({ name: "default", local: value.text });
  } else if (ts.isObjectLiteralExpression(value) && value.properties.every(isNamedValue)) {
    value.properties.forEach((item) => facts.exports.push({ name: item.name.text, local: valueName(item) }));
  } else {
    facts.definitions.push(definition(source, "default", statement, value));
  }
}

function isNamedValue(item) {
  if (ts.isShorthandPropertyAssignment(item)) {
    return true;
  }
  return ts.isPropertyAssignment(item) && ts.isIdentifier(item.name) && ts.isIdentifier(item.initializer);
}

function valueName(item) {
  return ts.isShorthandPropertyAssignment(item) ? item.name.text : item.initializer.text;
}

/** Overload signatures and the body after them are one function, from the first signature to the body's end. */
function mergeOverloads(definitions) {
  const result = [];
  let pending = null;
  for (const item of definitions) {
    if (pending && pending.name === item.name) {
      item.start = pending.start;
      item.uses = [...new Set([...pending.uses, ...item.uses])].sort();
    } else if (pending) {
      result.push(pending);
    }
    pending = item.signature ? item : null;
    if (!item.signature) {
      result.push(item);
    }
  }
  if (pending) {
    result.push(pending);
  }
  return result.map(({ signature, ...rest }) => rest);
}

/** Describe one definition. Its lines are the whole statement, and its uses come from *body*. */
function definition(source, name, statement, body) {
  return {
    name,
    start: lineOf(source, statement.getStart(source)),
    end: lineOf(source, statement.getEnd()),
    uses: usesIn(body),
  };
}

/** Return every name and dotted name chain (`a.b.c`) read inside a node. */
function usesIn(node) {
  const found = new Set();
  const visit = (child) => {
    if (ts.isIdentifier(child) && isReference(child)) {
      found.add(child.text);
    } else if (ts.isPropertyAccessExpression(child) || ts.isQualifiedName(child)) {
      const chain = dottedName(child);
      if (chain) {
        found.add(chain);
      }
    }
    ts.forEachChild(child, visit);
  };
  visit(node);
  return [...found].sort();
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

function dottedName(node) {
  const parts = [];
  let current = node;
  while (ts.isPropertyAccessExpression(current) || ts.isQualifiedName(current)) {
    const name = ts.isQualifiedName(current) ? current.right : current.name;
    if (!ts.isIdentifier(name)) {
      return null;
    }
    parts.unshift(name.text);
    current = ts.isQualifiedName(current) ? current.left : current.expression;
  }
  return ts.isIdentifier(current) ? [current.text, ...parts].join(".") : null;
}

function specifierName(item) {
  return (item.propertyName ?? item.name).text;
}

function stringText(node) {
  return node && ts.isStringLiteralLike(node) ? node.text : null;
}

function lineOf(source, position) {
  return source.getLineAndCharacterOfPosition(position).line + 1;
}
