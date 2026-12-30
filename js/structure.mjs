/** Read JavaScript and TypeScript sources into the facts Seams reports: code, leading comments and functions. */
import { ts } from "ts-morph";
import { cognitiveComplexity, FUNCTION_KINDS } from "./complexity.mjs";

const K = ts.SyntaxKind;

/** Read each `{path, text}` file. A file the parser rejects comes back with an `error` instead of facts. */
export function readStructure(files) {
  return { files: files.map(readFile) };
}

function readFile({ path, text }) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, scriptKind(path));
  const problems = source.parseDiagnostics ?? [];
  if (problems.length > 0) {
    return { path, error: ts.flattenDiagnosticMessageText(problems[0].messageText, " ") };
  }
  const functions = [];
  ts.forEachChild(source, (child) => collect(child, "", functions));
  return { path, code: source.statements.length > 0, comments: leadingComments(text), functions };
}

export function scriptKind(path) {
  if (path.endsWith(".tsx")) {
    return ts.ScriptKind.TSX;
  }
  return path.endsWith(".ts") ? ts.ScriptKind.TS : ts.ScriptKind.JSX;
}

/** Return the comments before the first statement, after any BOM or shebang, with touching `//` lines joined. */
export function leadingComments(fileText) {
  let text = fileText.startsWith("\uFEFF") ? fileText.slice(1) : fileText;
  if (text.startsWith("#!")) {
    const end = text.indexOf("\n");
    text = end === -1 ? "" : text.slice(end + 1);
  }
  const ranges = ts.getLeadingCommentRanges(text, 0) ?? [];
  const groups = [];
  ranges.forEach((range, index) => {
    const body = text.slice(range.pos, range.end);
    if (touchesPrevious(text, ranges, index)) {
      groups[groups.length - 1] += `\n${body}`;
    } else {
      groups.push(body);
    }
  });
  return groups;
}

function touchesPrevious(text, ranges, index) {
  const previous = ranges[index - 1];
  const current = ranges[index];
  if (!previous || previous.kind !== K.SingleLineCommentTrivia || current.kind !== K.SingleLineCommentTrivia) {
    return false;
  }
  return /^[ \t]*\r?\n[ \t]*$/.test(text.slice(previous.end, current.pos));
}

/** Score named functions outside any function. Anything inside a function counts toward that function. */
function collect(node, prefix, functions) {
  if (FUNCTION_KINDS.has(node.kind)) {
    if (node.body) {
      functions.push(scoreFunction(node, functionName(node, prefix)));
    }
    return;
  }
  const inner = innerPrefix(node, prefix);
  ts.forEachChild(node, (child) => collect(child, inner, functions));
}

function scoreFunction(node, name) {
  const source = node.getSourceFile();
  const first = source.getLineAndCharacterOfPosition(node.getStart(source)).line;
  const last = source.getLineAndCharacterOfPosition(node.end).line;
  const simple = name.startsWith("(") ? null : name.split(".").pop();
  return { name, line: first + 1, lines: last - first + 1, complexity: cognitiveComplexity(node, simple) };
}

/** Name a function after its own name, or the variable, property or assignment that holds it. */
function functionName(node, prefix) {
  if (node.kind === K.Constructor) {
    return `${prefix}constructor`;
  }
  const holder = holderName(node.parent);
  if (holder !== null) {
    return prefix + holder;
  }
  if (node.name) {
    return prefix + nameText(node.name);
  }
  if (isDefaultExport(node)) {
    return `${prefix}default`;
  }
  const line = node.getSourceFile().getLineAndCharacterOfPosition(node.getStart()).line + 1;
  return `(anonymous at line ${line})`;
}

function holderName(parent) {
  if (ts.isVariableDeclaration(parent) || ts.isPropertyDeclaration(parent) || ts.isPropertyAssignment(parent)) {
    return nameText(parent.name);
  }
  if (ts.isExportAssignment(parent)) {
    return "default";
  }
  if (ts.isBinaryExpression(parent) && parent.operatorToken.kind === K.EqualsToken) {
    return parent.left.getText();
  }
  return null;
}

/** Methods of a class or object get its name as a prefix, like `Parser.read` or `api.get`. */
function innerPrefix(node, prefix) {
  if (ts.isClassLike(node)) {
    const name = node.name ? node.name.text : holderName(node.parent) ?? (isDefaultExport(node) ? "default" : null);
    return `${prefix}${name ?? "(anonymous class)"}.`;
  }
  if (ts.isObjectLiteralExpression(node)) {
    const name = holderName(node.parent);
    return name === null ? prefix : `${prefix}${name}.`;
  }
  return prefix;
}

function isDefaultExport(node) {
  return (node.modifiers ?? []).some((modifier) => modifier.kind === K.DefaultKeyword);
}

function nameText(name) {
  if (ts.isIdentifier(name) || ts.isPrivateIdentifier(name) || ts.isStringLiteral(name)) {
    return name.text;
  }
  return name.getText();
}
