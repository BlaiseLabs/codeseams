/** Read one big JavaScript or TypeScript file for a split: each class's methods, each top-level piece, and what holds them. */
import { ts } from "ts-morph";
import {
  MoveProblem, bindSources, bindingsOf, checkParsed, exportedLocals, isDefault, isImport, isTypeOnly, lineOf, references,
  statementRange, topLevel,
} from "./move_source.mjs";

const K = ts.SyntaxKind;
const TYPED = /\.(ts|tsx|mts|cts)$/;
const LONG = 300; // lines, the same as GIANT in js_report.py
const PART = 10; // lines. Shorter parts are quicker read than listed
const HIDDEN = ts.ModifierFlags.Private | ts.ModifierFlags.Protected;

/** Answer a facts request: `path` and `text` of the file, and the `tests` that mention it as `{path, text}`. */
export function readSplitFacts({ path, text, tests = [] }) {
  const file = openFile(path, text);
  const seen = { read: searchedByTests(file, path, tests) };
  const classes = file.source.statements.filter((item) => ts.isClassDeclaration(item) && item.name)
    .map((item) => classFacts(file, item, seen));
  const commonjs = isCommonJs(file.source);
  return { path, commonjs, lines: text.split("\n").length - (text.endsWith("\n") ? 1 : 0), classes, pieces: pieceFacts(file, seen) };
}

/** Say whether a file loads others with require() and has no import or export of its own. */
export function isCommonJs(source) {
  const modern = source.statements.some((item) => isImport(item) || ts.isExportDeclaration(item) || ts.isExportAssignment(item)
    || (ts.canHaveModifiers(item) && (ts.getModifiers(item) ?? []).some((word) => word.kind === K.ExportKeyword)));
  return !modern && /\b(require\s*\(|module\.exports|exports\.)/.test(source.text);
}

/** Parse and bind one file on its own, so each name leads to the top-level thing it means. */
export function openFile(path, text) {
  const bound = bindSources(new Map([[path, text]]));
  const source = bound.file(path);
  checkParsed(path, source);
  const bindings = topLevel(source, bound.checker);
  const react = [...bindings.values()].find((item) => item.kind === "import" && item.local === "React");
  return {
    path, source, bindings, typed: TYPED.test(path),
    reads: (node) => references(node, bound.checker, bindings, react),
  };
}

export function linesOf(source, node) {
  const range = statementRange(source, node, false);
  return lineOf(source, range.end) - lineOf(source, range.start) + 1;
}

/** The key of a class member: its name, with `static ` in front for a static one, or null when it has no plain name. */
export function memberKey(member) {
  if (!member.name || !ts.isIdentifier(member.name)) {
    return null;
  }
  const fixed = ts.getCombinedModifierFlags(member) & ts.ModifierFlags.Static;
  return `${fixed ? "static " : ""}${member.name.text}`;
}

export const isHidden = (node) => Boolean(ts.getCombinedModifierFlags(node) & HIDDEN);

/** Every member a class marks private or protected, parameter properties too, by plain name. */
export function hiddenMembers(node) {
  const result = new Map();
  for (const member of node.members) {
    if (memberKey(member) && isHidden(member)) {
      result.set(member.name.text, [...(result.get(member.name.text) ?? []), member]);
    }
    for (const item of ts.isConstructorDeclaration(member) ? member.parameters : []) {
      if (isHidden(item) && ts.isIdentifier(item.name)) {
        result.set(item.name.text, [item]);
      }
    }
  }
  return result;
}

/** Group a class's methods by key, an overload's signatures with its body. */
export function methodGroups(node) {
  const groups = new Map();
  for (const member of node.members) {
    const key = ts.isMethodDeclaration(member) ? memberKey(member) : null;
    if (key) {
      groups.set(key, [...(groups.get(key) ?? []), member]);
    }
  }
  return groups;
}

function classFacts(file, node, seen) {
  const groups = methodGroups(node);
  const context = { file, node, seen, hidden: hiddenMembers(node), own: new Set([...groups.keys()].map(plain)) };
  const methods = [...groups].map(([name, members]) => ({
    name, line: lineOf(file.source, members[0].getStart(file.source)),
    lines: members.reduce((sum, member) => sum + linesOf(file.source, member), 0),
    doc: firstComment(file.source, members[0]), calls: calls(members, context.own).filter((other) => other !== plain(name)),
    reasons: reasons(members, context), opens: opens(members, context),
    uses: [...new Set(members.flatMap((member) => uses(file, member)))],
  }));
  const rest = node.members.filter((member) => !(ts.isMethodDeclaration(member) && memberKey(member)));
  for (const member of rest) {
    methods.push(otherMember(file, member));
  }
  return { name: node.name.text, line: lineOf(file.source, node.getStart(file.source)), lines: linesOf(file.source, node), methods };
}

export const plain = (key) => key.replace(/^static /, "");

/** A member that isn't a plain method always stays. Say why: the class's core, a getter, or a function kept in a field. */
function otherMember(file, member) {
  const value = ts.isPropertyDeclaration(member) ? member.initializer : null;
  const arrow = Boolean(value) && (ts.isArrowFunction(value) || ts.isFunctionExpression(value));
  const reason = arrow ? "field_function" : ts.isAccessor(member) ? "accessor" : "special";
  return {
    name: member.name?.getText(file.source) ?? "constructor", line: lineOf(file.source, member.getStart(file.source)),
    lines: linesOf(file.source, member), doc: "", calls: [], uses: [], opens: [], reasons: { [reason]: 1 },
  };
}

/** The private or protected members a moved method would need opened, itself included. */
function opens(members, { file, hidden }) {
  const found = new Set(members.filter((member) => file.typed && isHidden(member)).map((member) => member.name.text));
  members.forEach((member) => walk(member, (node) => {
    if (file.typed && ts.isPropertyAccessExpression(node) && hidden.has(node.name.text)) {
      found.add(node.name.text);
    }
  }));
  return [...found].sort();
}

function calls(members, own) {
  const found = new Set();
  members.forEach((member) => walk(member, (node) => {
    if (ts.isPropertyAccessExpression(node) && node.expression.kind === K.ThisKeyword && own.has(node.name.text)) {
      found.add(node.name.text);
    }
  }));
  return [...found].sort();
}

/** Return what holds a method in place, as reason to number of places. An empty answer means it can move as it is. */
function reasons(members, { file, seen, hidden, own }) {
  const out = {};
  const add = (name, count = 1) => {
    out[name] = (out[name] ?? 0) + count;
  };
  const name = members[0].name.text;
  if (members.some((member) => seen.read(member.getFullText(file.source)))) {
    add("read_as_text");
  }
  for (const member of members) {
    if (ts.getCombinedModifierFlags(member) & ts.ModifierFlags.Abstract) {
      add("special");
    }
    if ((ts.getDecorators(member) ?? []).length > 0) {
      add("decorated");
    }
    if (file.typed && isHidden(member)) {
      add("hidden");
    }
    if (member.type && member.type.kind === K.ThisType) {
      add("own_type");
    }
    walk(member, (node) => nodeReasons(node, { typed: file.typed, hidden, own, name, add }));
    assigned(file, member).forEach(() => add("own_file"));
  }
  return out;
}

function nodeReasons(node, { typed, hidden, own, name, add }) {
  if (ts.isPrivateIdentifier(node)) {
    add("hash_private");
  } else if (ts.isMetaProperty(node) || (ts.isIdentifier(node) && node.text === "__filename")) {
    add("own_file");
  } else if (ts.isPropertyAccessExpression(node)) {
    if (typed && hidden.has(node.name.text) && (node.expression.kind === K.ThisKeyword || ts.isIdentifier(node.expression))) {
      add("hidden");
    }
    if (node.expression.kind === K.SuperKeyword && node.name.text !== name && own.has(node.name.text)) {
      add("super");
    }
  }
}

/** The top-level names of this file a node sets again. An imported name can't be set, so that code must stay. */
export function assigned(file, node) {
  return file.reads(node).filter(({ id, binding }) => binding.kind !== "import" && isWrite(id)).map(({ binding }) => binding.local);
}

function isWrite(id) {
  let node = id;
  while (ts.isParenthesizedExpression(node.parent)) {
    node = node.parent;
  }
  const parent = node.parent;
  if (ts.isBinaryExpression(parent) && parent.left === node) {
    return parent.operatorToken.kind >= K.FirstAssignment && parent.operatorToken.kind <= K.LastAssignment;
  }
  return (ts.isPrefixUnaryExpression(parent) || ts.isPostfixUnaryExpression(parent))
    && (parent.operator === K.PlusPlusToken || parent.operator === K.MinusMinusToken);
}

/** Each top-level statement that defines something, with its size, what it uses and what holds it. */
function pieceFacts(file, seen) {
  const { source } = file;
  const exported = exportedLocals(source);
  const changed = new Set(source.statements.flatMap((item) => assigned(file, item)));
  const pieces = [];
  for (const statement of source.statements) {
    const names = bindingsOf(statement).filter((item) => item.kind === "def").map((item) => item.local);
    if (isImport(statement) || names.length === 0) {
      if (!isImport(statement) && !ts.isExportDeclaration(statement)) {
        pieces.push({ names: [], kind: "loose", line: lineOf(source, statement.getStart(source)),
          lines: linesOf(source, statement), uses: uses(file, statement), reasons: { loose: 1 }, doc: "" });
      }
      continue;
    }
    pieces.push({
      names, kind: pieceKind(statement), line: lineOf(source, statement.getStart(source)), lines: linesOf(source, statement),
      doc: firstComment(source, statement), uses: uses(file, statement).filter((name) => !names.includes(name)),
      exported: names.some((name) => exported.has(name)),
      reasons: pieceReasons(file, statement, names, { changed, seen }), inside: partsInside(source, statement),
    });
  }
  return pieces;
}

/** Map a long function: each named function written inside it, with its line, so a reader can jump instead of scroll. */
function partsInside(source, statement) {
  const body = linesOf(source, statement) < LONG ? null : outerFunction(statement)?.body;
  if (!body || !ts.isBlock(body)) {
    return [];
  }
  return body.statements.flatMap((item) => namedFunctions(item)
    .map((name) => ({ name, line: lineOf(source, item.getStart(source)), lines: linesOf(source, item) })))
    .filter((part) => part.lines >= PART);
}

function outerFunction(statement) {
  if (ts.isFunctionDeclaration(statement)) {
    return statement;
  }
  return ts.isVariableStatement(statement) ? innerFunction(statement.declarationList.declarations[0].initializer) : null;
}

/** Name the functions one statement declares, `function save()` or `const save = useCallback(...)`. */
function namedFunctions(statement) {
  if (ts.isFunctionDeclaration(statement)) {
    return statement.name ? [statement.name.text] : [];
  }
  const declared = ts.isVariableStatement(statement) ? statement.declarationList.declarations : [];
  return declared.filter((item) => ts.isIdentifier(item.name) && innerFunction(item.initializer)).map((item) => item.name.text);
}

const uses = (file, node) => [...new Set(file.reads(node).filter(({ binding }) => binding.kind === "def")
  .map(({ binding }) => binding.local))].sort();

function pieceKind(statement) {
  if (ts.isFunctionDeclaration(statement)) {
    return "function";
  }
  if (ts.isClassDeclaration(statement)) {
    return "class";
  }
  if (isTypeOnly(statement) || ts.isEnumDeclaration(statement)) {
    return "type";
  }
  const first = ts.isVariableStatement(statement) ? innerFunction(statement.declarationList.declarations[0].initializer) : null;
  return first ? "function" : "data";
}

/** Look through wrappers such as memo(...) and forwardRef(...) for a function kept in a constant. */
function innerFunction(node) {
  let found = node;
  while (found && ts.isCallExpression(found) && found.arguments.length > 0) {
    [found] = found.arguments;
  }
  return found && (ts.isArrowFunction(found) || ts.isFunctionExpression(found)) ? found : null;
}

function pieceReasons(file, statement, names, { changed, seen }) {
  const out = {};
  const typesOnly = isTypeOnly(statement);
  if (isDefault(statement) || file.source.statements.some((item) => ts.isExportAssignment(item)
    && ts.isIdentifier(item.expression) && names.includes(item.expression.text))) {
    out.default_export = 1;
  }
  if (names.some((name) => changed.has(name)) || (!typesOnly && assigned(file, statement).length > 0)) {
    out.own_file = 1;
  }
  if (seen.read(statement.getFullText(file.source))) {
    out.read_as_text = 1;
  }
  walk(statement, (node) => {
    if (ts.isMetaProperty(node) || (ts.isIdentifier(node) && ["__filename", "__dirname"].includes(node.text))) {
      out.own_file = (out.own_file ?? 0) + 1;
    }
  });
  if (ts.canHaveModifiers(statement) && (ts.getModifiers(statement) ?? []).some((item) => item.kind === K.DeclareKeyword)) {
    out.special = 1;
  }
  return out;
}

const PARTS_OF_TYPES = new Set(["Omit", "Pick", "Partial", "Required", "Readonly", "Record", "Mutable", "Writable"]);

/** Say whether any of these files names part of this file's types, such as Pick<Queue, "add"> or Omit<typeof queue, "id">. */
export function usedInPart({ path, files }) {
  const stem = path.split("/").pop().replace(/\.[^.]+$/, "");
  return files.some((file) => {
    const source = ts.createSourceFile(file.path, file.text, ts.ScriptTarget.Latest, true);
    const ours = importedFrom(source, stem);
    let found = false;
    walk(source, (node) => {
      found = found || (ts.isTypeReferenceNode(node) && PARTS_OF_TYPES.has(node.typeName.getText(source))
        && (node.typeArguments ?? []).some((type) => mentions(type, ours)));
    });
    return found;
  });
}

function importedFrom(source, stem) {
  const names = new Set();
  walk(source, (node) => {
    const from = ts.isImportDeclaration(node) ? node.moduleSpecifier.text : "";
    if (from.split("/").pop().replace(/\.[^.]+$/, "") === stem) {
      walk(node, (item) => ts.isIdentifier(item) && names.add(item.text));
    }
    const loaded = ts.isVariableDeclaration(node) && node.initializer ? node.initializer.getText(source) : "";
    if (/\b(import|require)\s*\(/.test(loaded) && new RegExp(`/${stem.replace(/[^\w-]/g, "\\$&")}(\\.\\w+)?["'\x60]`).test(loaded)) {
      walk(node.name, (item) => ts.isIdentifier(item) && names.add(item.text));
    }
  });
  return names;
}

function mentions(type, names) {
  let found = false;
  walk(type, (node) => {
    found = found || (ts.isIdentifier(node) && names.has(node.text));
  });
  return found;
}

const SEARCHES = new Set(["indexOf", "lastIndexOf", "includes", "match", "matchAll", "doesNotMatch", "search", "split", "test", "exec",
  "startsWith", "endsWith", "count", "slice", "ok", "RegExp"]);
const FEW = 3; // a search that finds more places than this looks for something general, not for one method
const SHORTEST = 6; // a shorter string is found everywhere and says nothing about one method

/**
 * Some tests open a source file as text and search it. Return a function that says whether such a test searches for
 * something inside a piece of this file's code, leaving out searches that find it in many places. Only the parts of a test file that open this file count.
 */
function searchedByTests(file, path, tests) {
  const [leaf, folder] = path.split("/").reverse();
  const strings = new Set();
  const patterns = [];
  for (const test of tests) {
    if (!test.text.includes(leaf) || !/readFile(Sync)?\s*\(/.test(test.text)) {
      continue;
    }
    const source = ts.createSourceFile(test.path, test.text, ts.ScriptTarget.Latest, true);
    for (const part of partsThatOpen(source, leaf, folder)) {
      walk(part, (node) => {
        if (node.kind === K.RegularExpressionLiteral) {
          patterns.push(pattern(node.getText(source)));
        } else if (ts.isStringLiteralLike(node) && node.text.length >= SHORTEST && isSearched(node)) {
          strings.add(node.text);
        }
      });
    }
  }
  const usable = patterns.filter((item) => item && !item.test("") && !item.test("a b; c(d) = e {f} // g"));
  const searches = [...[...strings].map((text) => (code) => code.includes(text)), ...usable.map((item) => (code) => item.test(code))];
  const places = file.source.statements.flatMap((item) => (ts.isClassDeclaration(item) ? [...item.members] : [item]))
    .map((item) => item.getFullText(file.source));
  const telling = searches.filter((finds) => places.filter(finds).length <= FEW);
  return (code) => telling.some((finds) => finds(code));
}

function isSearched(node) {
  const call = node.parent;
  const name = ts.isCallExpression(call) || ts.isNewExpression(call) ? call.expression : undefined;
  return name !== undefined && SEARCHES.has(ts.isPropertyAccessExpression(name) ? name.name.text : name.getText());
}

function pattern(written) {
  const end = written.lastIndexOf("/");
  try {
    return new RegExp(written.slice(1, end), written.slice(end + 1).replace(/[gy]/g, ""));
  } catch {
    return null;
  }
}

/** The top-level parts of a test file that name this file, or use a top-level value made from it. */
function partsThatOpen(source, leaf, folder) {
  const named = source.statements.filter((item) => !ts.isImportDeclaration(item) && namesFile(item, source, leaf, folder));
  const values = new Set(named.filter(ts.isVariableStatement).flatMap((item) => item.declarationList.declarations)
    .filter((item) => ts.isIdentifier(item.name)).map((item) => item.name.text));
  return source.statements.filter((item) => named.includes(item) || usesAny(item, values));
}

function namesFile(statement, source, leaf, folder) {
  let found = false;
  walk(statement, (node) => {
    if (ts.isStringLiteralLike(node)) {
      const whole = folder ? `${folder}/${leaf}` : leaf;
      found = found || node.text.endsWith(whole)
        || (node.text === leaf && (!folder || source.text.includes(`'${folder}'`) || source.text.includes(`"${folder}"`)));
    }
  });
  return found;
}

function usesAny(statement, names) {
  let found = false;
  walk(statement, (node) => {
    found = found || (ts.isIdentifier(node) && names.has(node.text));
  });
  return found;
}

function firstComment(source, node) {
  const comments = ts.getLeadingCommentRanges(source.text, node.pos) ?? [];
  const last = comments[comments.length - 1];
  if (!last) {
    return "";
  }
  const block = source.text.slice(last.kind === K.MultiLineCommentTrivia ? last.pos : comments[0].pos, last.end);
  const line = block.split("\n").map((item) => item.replace(/^\s*(\/\*\*?|\*\/?|\/\/)\s?/, "").replace(/\*\/\s*$/, "").trim())
    .find((item) => item && !/^[-=]+$/.test(item));
  return (line ?? "").slice(0, 100);
}

export function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}

export { MoveProblem };
