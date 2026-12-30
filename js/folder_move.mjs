/** Read every module path a file writes, so files can move to a subfolder with their import paths kept right. */
import { ts } from "ts-morph";
import { parse } from "./move_source.mjs";

const K = ts.SyntaxKind;
const MOCKERS = new Set(["vi", "vitest", "jest"]);
const MOCKS = new Set(["mock", "unmock", "doMock", "doUnmock", "importActual", "importMock", "requireActual", "requireMock",
  "setMock", "createMockFromModule", "unstable_mockModule"]);
const PLACE_WORDS = /\b(__dirname|__filename|import\.meta)\b/;

/**
 * For each `{path, text}` return `paths`, each with its text, place and kind (import, mock), the other `strings` it
 * holds, each path it puts together while running with a NUL for every part not known yet (`built`), and `placed`,
 * whether it reads its own location.
 */
export function readModulePaths(files) {
  return { files: files.map(({ path, text }) => readOne(path, text)) };
}

function readOne(path, text) {
  const source = parse(path, text);
  if ((source.parseDiagnostics ?? []).length > 0) {
    return { path, error: "it cannot be parsed" };
  }
  const found = { path, paths: [], strings: [], built: [], placed: PLACE_WORDS.test(text) };
  const visit = (node) => {
    const named = modulePath(node);
    if (named) {
      note(found, source, named);
    } else if (ts.isStringLiteralLike(node) && !isModulePath(node)) {
      found.strings.push(node.text);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

/** Record one module path, or the known parts of one that is put together while the program runs. */
function note(found, source, { node, kind }) {
  if (ts.isStringLiteralLike(node)) {
    found.paths.push({ text: node.text, start: node.getStart(source) + 1, end: node.end - 1, kind });
  } else {
    found.built.push(knownParts(node));
  }
}

/** Write `./views/${name}.js` or "./views/" + name + ".js" as its known text, with a NUL where each unknown part goes. */
function knownParts(node) {
  if (ts.isStringLiteralLike(node)) {
    return node.text;
  }
  if (ts.isTemplateExpression(node)) {
    return node.head.text + node.templateSpans.map((span) => knownParts(span.expression) + span.literal.text).join("");
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === K.PlusToken) {
    return knownParts(node.left) + knownParts(node.right);
  }
  return "\0";
}

function modulePath(node) {
  if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier) {
    return { node: node.moduleSpecifier, kind: "import" };
  }
  if (ts.isExternalModuleReference(node)) {
    return { node: node.expression, kind: "import" };
  }
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
    return { node: node.argument.literal, kind: "import" };
  }
  if (ts.isModuleDeclaration(node) && ts.isStringLiteral(node.name)) {
    return { node: node.name, kind: "import" };
  }
  return ts.isCallExpression(node) && node.arguments.length > 0 ? calledPath(node) : null;
}

function calledPath(node) {
  const called = node.expression;
  if (called.kind === K.ImportKeyword || isRequire(called)) {
    return { node: node.arguments[0], kind: "import" };
  }
  const mocks = ts.isPropertyAccessExpression(called) && ts.isIdentifier(called.expression)
    && MOCKERS.has(called.expression.text) && MOCKS.has(called.name.text);
  // vi.mock(import("./file")) holds an import of its own, which is read when the walk gets there.
  return mocks && !ts.isCallExpression(node.arguments[0]) ? { node: node.arguments[0], kind: "mock" } : null;
}

function isRequire(called) {
  const name = ts.isPropertyAccessExpression(called) && called.name.text === "resolve" ? called.expression : called;
  return ts.isIdentifier(name) && name.text === "require";
}

function isModulePath(node) {
  const holder = ts.isLiteralTypeNode(node.parent) ? node.parent.parent : node.parent;
  return modulePath(holder)?.node === node;
}
