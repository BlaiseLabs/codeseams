/** Read JavaScript and TypeScript sources into what the guessing score needs: names, purpose comments and an outline. */
import { ts } from "ts-morph";
import { leadingComments, scriptKind } from "./structure.mjs";

const K = ts.SyntaxKind;
const DECLARATIONS = new Set([
  K.FunctionDeclaration,
  K.ClassDeclaration,
  K.InterfaceDeclaration,
  K.TypeAliasDeclaration,
  K.EnumDeclaration,
  K.ModuleDeclaration,
  K.VariableStatement,
  K.ExportAssignment,
]);

/** Read each `{path, text}` file. A file the parser rejects comes back with an `error` instead of facts. */
export function readScoreFacts(files) {
  return { files: files.map(readFile) };
}

function readFile({ path, text }) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, scriptKind(path));
  const problems = source.parseDiagnostics ?? [];
  if (problems.length > 0) {
    return { path, error: ts.flattenDiagnosticMessageText(problems[0].messageText, " ") };
  }
  const names = source.statements.flatMap(statementNames);
  return {
    path,
    definitions: [...new Set(names)],
    comments: leadingComments(text),
    outline: outlineLines(source),
    places: places(source),
  };
}

/** Say on which line each top-level name starts, and each method as Class.method. */
function places(source) {
  const found = {};
  const line = (node) => source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
  for (const statement of source.statements) {
    statementNames(statement).forEach((name) => { found[name] ??= line(statement); });
    for (const member of ts.isClassDeclaration(statement) && statement.name ? statement.members : []) {
      if (member.name && ts.isIdentifier(member.name) && (member.body || ts.isPropertyDeclaration(member))) {
        found[`${statement.name.text}.${member.name.text}`] ??= line(member);
      }
    }
  }
  return found;
}

/** Name the functions, classes, types and variables one top-level statement defines. */
function statementNames(statement) {
  if (ts.isVariableStatement(statement)) {
    return statement.declarationList.declarations.flatMap((item) => bindingNames(item.name));
  }
  if (ts.isExpressionStatement(statement)) {
    return exportedName(statement.expression);
  }
  if (DECLARATIONS.has(statement.kind) && statement.name && ts.isIdentifier(statement.name)) {
    return [statement.name.text];
  }
  return [];
}

/** Return every name a plain or destructuring binding creates. */
function bindingNames(name) {
  if (ts.isIdentifier(name)) {
    return [name.text];
  }
  return name.elements.flatMap((element) => (ts.isOmittedExpression(element) ? [] : bindingNames(element.name)));
}

/** A CommonJS `exports.name = ...` or `module.exports.name = ...` defines `name`. */
function exportedName(expression) {
  if (!ts.isBinaryExpression(expression) || expression.operatorToken.kind !== K.EqualsToken) {
    return [];
  }
  const target = expression.left;
  if (!ts.isPropertyAccessExpression(target)) {
    return [];
  }
  const owner = target.expression.getText();
  return owner === "exports" || owner === "module.exports" ? [target.name.text] : [];
}

/** Return the 1-based lines that outline a file: each definition's first line and the comments just above it. */
function outlineLines(source) {
  const kept = new Set();
  keepComments(source, 0, kept);
  for (const statement of source.statements) {
    if (!isOutlined(statement)) {
      continue;
    }
    keepNode(source, statement, kept);
    const members = ts.isClassLike(statement) ? statement.members : [];
    members.forEach((member) => keepNode(source, member, kept));
  }
  return [...kept].sort((a, b) => a - b);
}

function isOutlined(statement) {
  return DECLARATIONS.has(statement.kind) || statementNames(statement).length > 0;
}

function keepNode(source, node, kept) {
  keepComments(source, node.pos, kept);
  kept.add(lineOf(source, node.getStart(source)));
}

function keepComments(source, position, kept) {
  for (const range of ts.getLeadingCommentRanges(source.text, position) ?? []) {
    for (let line = lineOf(source, range.pos); line <= lineOf(source, range.end); line += 1) {
      kept.add(line);
    }
  }
}

function lineOf(source, position) {
  return source.getLineAndCharacterOfPosition(position).line + 1;
}
