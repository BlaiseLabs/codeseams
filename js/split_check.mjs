/** Check a class split without running it: every member is still there once, with the same code, apart from listed edits. */
import { ts } from "ts-morph";
import { parse } from "./move_source.mjs";
import { memberKey } from "./split_facts.mjs";

const K = ts.SyntaxKind;
const DROPPED = new Set([K.ExportKeyword, K.PrivateKeyword, K.ProtectedKeyword, K.PublicKeyword]);

/** `before` is the original `{path, text}`, `after` the same file and its helpers, `class` its name and `parts` the helpers' names. */
export function checkSplit({ before, after, class: name, parts }) {
  const old = membersOf([parse(before.path, before.text)], [name]);
  const now = membersOf(after.map((file) => parse(file.path, file.text)), [name, ...parts]);
  const problems = [];
  for (const [key, code] of old) {
    const found = now.get(key) ?? [];
    if (found.length === 0) {
      problems.push(`${name}.${key} is gone`);
    } else if (found.length !== code.length) {
      problems.push(`${name}.${key} is there ${found.length} times, not ${code.length}`);
    } else if (found.some((text, index) => text !== code[index])) {
      problems.push(`${name}.${key} changed`);
    }
  }
  [...now.keys()].filter((key) => !old.has(key)).forEach((key) => problems.push(`${name}.${key} is new`));
  return { members: [...old.values()].reduce((sum, item) => sum + item.length, 0), problems };
}

/**
 * Check that every top-level definition of the original file is still there once with the same code, in it or in a file
 * split from it, and that the original still exports every name it did. `skip` names the classes checkSplit looks at.
 */
export function checkPieces({ before, after, skip = [] }) {
  const source = parse(before.path, before.text);
  const old = definitionsOf([source], skip);
  const now = definitionsOf(after.map((file) => parse(file.path, file.text)), skip);
  const problems = [];
  for (const [name, code] of old) {
    const found = now.get(name) ?? [];
    if (found.join("\n") !== code.join("\n")) {
      problems.push(found.length === 0 ? `${name} is gone` : `${name} changed`);
    }
  }
  const kept = exportsOf(parse(before.path, after.find((file) => file.path === before.path).text));
  exportsOf(source).forEach((name) => kept.has(name) || problems.push(`${before.path} no longer exports ${name}`));
  return { definitions: old.size, problems };
}

function definitionsOf(sources, skip) {
  const result = new Map();
  for (const source of sources) {
    for (const node of source.statements) {
      const names = namesOf(node, source);
      if (names[0] && !skip.includes(names[0]) && !isLoad(node, source)) {
        const key = names.join(", ");
        result.set(key, [...(result.get(key) ?? []), tokens(node, source)]);
      }
    }
  }
  return result;
}

const isLoad = (node, source) => ts.isVariableStatement(node)
  && node.declarationList.declarations.every((item) => /^require\s*\(/.test(item.initializer?.getText(source) ?? ""));

function exportsOf(source) {
  return new Set(source.statements.flatMap((node) => exportedBy(node, source)));
}

/** The names one top-level statement exports, `default` for the main one. */
function exportedBy(node, source) {
  if (ts.isExportAssignment(node)) {
    return ["default"];
  }
  if (ts.isExportDeclaration(node)) {
    const clause = node.exportClause;
    return clause && ts.isNamedExports(clause) ? clause.elements.map((item) => item.name.text) : [node.getText(source)];
  }
  const words = ts.canHaveModifiers(node) ? (ts.getModifiers(node) ?? []).map((word) => word.kind) : [];
  if (!words.includes(K.ExportKeyword)) {
    return [];
  }
  return words.includes(K.DefaultKeyword) ? ["default"] : namesOf(node, source);
}

function namesOf(node, source) {
  return ts.isVariableStatement(node) ? node.declarationList.declarations.map((item) => item.name.getText(source)) : [node.name?.text];
}

function membersOf(sources, names) {
  const result = new Map();
  for (const source of sources) {
    for (const node of source.statements.filter((item) => ts.isClassDeclaration(item) && names.includes(item.name?.text))) {
      for (const member of node.members.filter((item) => !ts.isSemicolonClassElement(item) && !isListing(item, source))) {
        const key = memberKey(member) ?? member.name?.getText(source) ?? K[member.kind];
        result.set(key, [...(result.get(key) ?? []), tokens(member, source)]);
      }
    }
  }
  return result;
}

/** A member as its tokens, without comments, layout, access words, a `this` type or the super() a new parent needs. */
function tokens(member, source) {
  const out = [];
  const visit = (node) => {
    if (DROPPED.has(node.kind) || isThisParameter(node) || isBareSuper(node, member)) {
      return;
    }
    if (node.getChildCount(source) === 0) {
      const text = node.getText(source);
      if (text !== "") {
        out.push(text);
      }
      return;
    }
    const kids = node.getChildren(source);
    kids.forEach((kid, index) => {
      const afterThis = kid.kind === K.CommaToken && index > 0 && isThisParameter(kids[index - 1]);
      if (!afterThis && !ts.isJSDoc(kid)) {
        visit(kid);
      }
    });
  };
  visit(member);
  return out.join(" ");
}

/** A `declare add: OmitThisParameter<...>` line, which only repeats the type of a method that moved. */
const isListing = (member, source) => ts.isPropertyDeclaration(member) && Boolean(member.type?.getText(source).startsWith("OmitThisParameter<"));

const isThisParameter = (node) => ts.isParameter(node) && ts.isIdentifier(node.name) && node.name.text === "this";

function isBareSuper(node, member) {
  return ts.isConstructorDeclaration(member) && ts.isExpressionStatement(node) && node.parent === member.body
    && ts.isCallExpression(node.expression) && node.expression.expression.kind === K.SuperKeyword && node.expression.arguments.length === 0;
}
