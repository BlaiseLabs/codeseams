/** Split one JavaScript or TypeScript class into a chain of helper classes, each in its own file, methods word for word. */
import { ts } from "ts-morph";
import { Edits, cutRange, element, importClause, moduleLine } from "./move_edits.mjs";
import {
  MoveProblem, bindingIdentifiers, exportedLocals, importPoint, importStyle, isDefault, isRequire, isTypeOnly, newlineOf, parse, statementRange,
} from "./move_source.mjs";
import { hiddenMembers, isCommonJs, isHidden, memberKey, methodGroups, openFile, plain, walk } from "./split_facts.mjs";

const K = ts.SyntaxKind;

/**
 * Answer a split request: the file's `path` and `text`, the `class` name, and `parts` as `{file, name, doc, methods}`.
 * The class ends up extending the last part, each part extends the one before it, and the first extends what the class
 * extended. So every method is found as before. Returns the new text of each file and every edit made inside the code.
 */
export function splitClass(request) {
  try {
    return new Splitter(request).run();
  } catch (error) {
    if (error instanceof MoveProblem) {
      return { problem: error.message };
    }
    throw error;
  }
}

class Splitter {
  constructor({ path, text, class: name, parts, shared = null, partial = false }) {
    this.file = openFile(path, text);
    this.source = this.file.source;
    this.text = text;
    this.nl = newlineOf(text);
    this.parts = parts;
    this.node = this.source.statements.find((item) => ts.isClassDeclaration(item) && item.name?.text === name);
    if (!this.node) {
      throw new MoveProblem(`${path} has no class ${name}.`);
    }
    this.name = name;
    this.groups = methodGroups(this.node);
    this.edits = new Edits();
    this.log = [];
    this.exports = new Set();
    this.style = importStyle(this.source);
    this.commonjs = isCommonJs(this.source);
    this.shared = shared;
    this.partial = partial;
    this.lowered = new Set();
  }

  run() {
    this.moving = new Map(this.parts.flatMap((part) => part.methods.map((method) => [method, part])));
    this.check();
    this.moved = [...this.moving.keys()].flatMap((key) => this.groups.get(key));
    this.openHidden();
    const files = {};
    this.parts.forEach((part, index) => {
      files[part.file] = this.helper(part, this.parts[index - 1] ?? null);
    });
    if (this.lowered.size > 0) {
      files[this.shared] = this.sharedFile();
    }
    this.editOriginal();
    files[this.file.path] = this.original();
    for (const [path, text] of Object.entries(files)) {
      const problems = parse(path, text).parseDiagnostics ?? [];
      if (problems.length > 0) {
        throw new MoveProblem(`After the split ${path} would not parse, so nothing was changed.`);
      }
    }
    return { files, edits: this.log, exported: [...this.exports].sort() };
  }

  check() {
    const count = this.parts.reduce((sum, part) => sum + part.methods.length, 0);
    if (count !== this.moving.size) {
      throw new MoveProblem("A method is listed in two parts.");
    }
    const taken = new Set([...this.file.bindings.values()].map((binding) => binding.local));
    for (const part of this.parts) {
      if (taken.has(part.name)) {
        throw new MoveProblem(`${this.file.path} already has something called ${part.name}.`);
      }
      const missing = part.methods.find((method) => !this.groups.has(method));
      if (missing) {
        throw new MoveProblem(`${this.name} has no method ${missing}.`);
      }
    }
  }

  /** Drop the word private or protected where a moved method needs a member from the other side of the split. */
  openHidden() {
    if (!this.file.typed) {
      return;
    }
    const hidden = hiddenMembers(this.node);
    const wanted = new Set(this.moved.filter(isHidden).map((member) => member.name.text));
    this.moved.forEach((member) => walk(member, (node) => {
      if (ts.isPropertyAccessExpression(node) && hidden.has(node.name.text)) {
        wanted.add(node.name.text);
      }
    }));
    this.opened = new Set(wanted);
    for (const name of wanted) {
      for (const member of hidden.get(name) ?? []) {
        this.open(member, name);
      }
    }
  }

  open(member, name) {
    const word = ts.getModifiers(member).find((item) => [K.PrivateKeyword, K.ProtectedKeyword].includes(item.kind));
    const start = word.getStart(this.source);
    const next = ts.skipTrivia(this.text, word.getEnd());
    const before = word.getText(this.source);
    const after = ts.isParameter(member) ? "public" : "";
    this.log.push({ method: `${this.name}.${name}`, why: "hidden", before, after });
    this.edits.add("inside", start, after ? word.getEnd() : next, after);
  }

  /** Write one helper file: its purpose, the imports its methods use, and the class with the methods unchanged. */
  helper(part, previous) {
    const members = part.methods.flatMap((key) => this.groups.get(key)).sort((a, b) => a.pos - b.pos);
    const body = members.map((member) => this.memberText(member, part));
    const parent = previous ? previous.name : this.parentText();
    const heads = [...(this.node.typeParameters ?? []), ...(previous ? [] : this.parentNodes())];
    const lines = this.importLines([...members, ...heads], this.usesThis(members));
    if (previous) {
      lines.push(this.load(previous.name, previous.file));
    }
    const doc = `// ${part.doc.trim()}`;
    const note = `// Part of ${this.name} in ${this.file.path.split("/").pop()}, split out by Seams. The methods are unchanged.`;
    const args = previous ? this.typeArgs() : "";
    const extend = parent ? ` extends ${parent}${args}` : "";
    const word = this.commonjs ? "" : "export ";
    const head = `${word}class ${part.name}${this.typeParams()}${extend} {`;
    const tail = this.commonjs ? ["", `module.exports = { ${part.name} };`] : [];
    return [doc, note, ...this.strict(), "", ...lines, ...(lines.length > 0 ? [""] : []), head, body.join(this.nl + this.nl), "}",
      ...tail, ""].join(this.nl);
  }

  /** The 'use strict' line, when the original file has one. */
  strict() {
    const first = this.source.statements[0];
    return first && ts.isExpressionStatement(first) && ts.isStringLiteral(first.expression) ? [first.getText(this.source)] : [];
  }

  /** Load one name from a file next to this one, with import or with require() as the file itself does. */
  load(names, path) {
    return this.commonjs ? `const { ${names} } = require('./${path.split("/").pop()}');` : this.line(importClause({ named: [names] }), path);
  }

  usesThis(members) {
    return this.file.typed && members.some((member) => needsThis(member));
  }

  typeParams() {
    const params = this.node.typeParameters;
    return params?.length ? `<${params.map((item) => item.getText(this.source)).join(", ")}>` : "";
  }

  typeArgs() {
    const params = this.node.typeParameters;
    return params?.length ? `<${params.map((item) => item.name.text).join(", ")}>` : "";
  }

  extendsClause() {
    return (this.node.heritageClauses ?? []).find((item) => item.token === K.ExtendsKeyword) ?? null;
  }

  parentNodes() {
    return this.extendsClause()?.types ?? [];
  }

  parentText() {
    return this.parentNodes()[0]?.getText(this.source) ?? "";
  }

  /** One method's text with its comments. The edits are a `this` type for TypeScript and any dropped private word. */
  memberText(member, part) {
    const range = statementRange(this.source, member, false);
    const start = this.text.lastIndexOf("\n", range.start - 1) + 1;
    const from = this.text.slice(start, range.start).trim() === "" ? start : range.start;
    const inside = new Edits();
    for (const edit of this.edits.byFile.get("inside") ?? []) {
      if (edit.start >= from && edit.end <= range.end) {
        inside.add("part", edit.start - from, edit.end - from, edit.text);
      }
    }
    if (this.file.typed && needsThis(member)) {
      const type = this.thisType(member);
      const open = member.parameters.pos;
      const gap = this.text.slice(open, member.parameters[0]?.getStart(this.source) ?? open);
      const inserted = member.parameters.length === 0 ? `this: ${type}`
        : gap.includes("\n") ? `${gap}this: ${type},` : `this: ${type}, `;
      inside.add("part", open - from, open - from, inserted);
      this.log.push({ method: `${this.name}.${memberKey(member)}`, why: "this_type", before: "", after: `this: ${type}`, part: part.name });
    }
    return inside.apply("part", this.text.slice(from, range.end));
  }

  thisType(member) {
    const fixed = ts.getCombinedModifierFlags(member) & ts.ModifierFlags.Static;
    return fixed ? `typeof ${this.name}` : `${this.name}${this.typeArgs()}`;
  }

  /** The import lines a helper needs, copied from the original file's own, plus what the original file defines. */
  importLines(nodes, needsClass) {
    const wanted = new Map();
    for (const { id, binding } of nodes.flatMap((node) => this.file.reads(node))) {
      const seen = wanted.get(binding.local) ?? { binding, value: false };
      seen.value = seen.value || !inType(id);
      wanted.set(binding.local, seen);
    }
    if (needsClass && !wanted.has(this.name)) {
      wanted.set(this.name, { binding: { kind: "def", local: this.name, statement: this.node }, value: false });
    }
    if (this.commonjs) {
      return this.requireLines([...wanted.values()].map(({ binding }) => binding));
    }
    const imports = [...wanted.values()].filter(({ binding }) => binding.kind === "import");
    const local = [...wanted.values()].filter(({ binding }) => binding.kind !== "import");
    return [...this.copied(imports), ...this.fromOriginal(local)];
  }

  /**
   * The require() lines a helper needs. What the original file defines goes into one shared file below both, since two
   * files that require each other would see each other half loaded.
   */
  requireLines(bindings) {
    const lines = [];
    const loaded = bindings.filter((item) => item.kind === "require").sort((a, b) => a.statement.pos - b.statement.pos);
    for (const statement of new Set(loaded.map((item) => item.statement))) {
      lines.push(...requireLine(statement, new Set(loaded.map((item) => item.local)), this.source));
    }
    const own = bindings.filter((item) => item.kind === "def").map((item) => item.local).sort();
    if (own.length > 0) {
      own.forEach((name) => this.lower(name));
      lines.push(this.load(own.join(", "), this.shared));
    }
    return lines;
  }

  /** Mark a definition, and all it uses, to go into the shared file. */
  lower(name) {
    const binding = [...this.file.bindings.values()].find((item) => item.local === name);
    if (binding.statement === this.node || !this.shared) {
      throw new MoveProblem(`A moved method uses ${name}, which can't leave ${this.file.path}.`);
    }
    if (this.lowered.has(binding.statement)) {
      return;
    }
    this.lowered.add(binding.statement);
    this.file.reads(binding.statement).filter((item) => item.binding.kind === "def").forEach((item) => this.lower(item.binding.local));
  }

  loweredNames() {
    return [...this.file.bindings.values()].filter((item) => this.lowered.has(item.statement)).map((item) => item.local);
  }

  sharedFile() {
    const statements = this.source.statements.filter((item) => this.lowered.has(item));
    const loaded = statements.flatMap((item) => this.file.reads(item)).map(({ binding }) => binding).filter((item) => item.kind === "require");
    const texts = statements.map((item) => {
      const range = statementRange(this.source, item, item === this.source.statements[0]);
      return this.text.slice(range.start, range.end);
    });
    const lines = [...new Set(loaded.map((item) => item.statement))].sort((a, b) => a.pos - b.pos)
      .flatMap((item) => requireLine(item, new Set(loaded.map((binding) => binding.local)), this.source));
    return [`// Small pieces ${this.name} and its parts both use.`, `// Moved out of ${this.file.path.split("/").pop()} by Seams, unchanged.`,
      ...this.strict(), "", ...lines, ...(lines.length > 0 ? [""] : []), texts.join(this.nl), "",
      `module.exports = { ${this.loweredNames().join(", ")} };`, ""].join(this.nl);
  }

  copied(imports) {
    const groups = new Map();
    for (const item of imports.sort((a, b) => a.binding.decl.pos - b.binding.decl.pos)) {
      groups.set(item.binding.decl, [...(groups.get(item.binding.decl) ?? []), item]);
    }
    return [...groups].flatMap(([decl, items]) => this.copyLines(decl, items));
  }

  copyLines(decl, items) {
    const spec = decl.moduleSpecifier?.text;
    if (spec === undefined) {
      return [decl.getText(this.source)];
    }
    const typed = this.file.typed;
    const only = (item) => typed && (item.binding.typeOnly || !item.value);
    const named = items.filter((item) => item.binding.form === "named");
    const lines = items.filter((item) => item.binding.form !== "named").map((item) => moduleLine("import", importClause({
      typeOnly: only(item), ...(item.binding.form === "default" ? { name: item.binding.local } : { namespace: item.binding.local }),
    }), spec, this.style));
    if (named.length > 0) {
      const all = named.every(only);
      const words = named.map((item) => element(item.binding.imported, item.binding.local, !all && only(item)));
      const tail = decl.attributes ? ` ${decl.attributes.getText(this.source)}` : "";
      const line = moduleLine("import", importClause({ typeOnly: all, named: words }), spec, this.style);
      lines.push(tail ? line.replace(/;?$/, `${tail}${this.style?.semicolon === false ? "" : ";"}`) : line);
    }
    return lines;
  }

  fromOriginal(local) {
    if (local.length === 0) {
      return [];
    }
    const exported = exportedLocals(this.source);
    const lines = [];
    const words = [];
    const only = (item) => this.file.typed && (!item.value || isTypeOnly(item.binding.statement));
    const plain = local.filter((item) => !isDefault(item.binding.statement));
    for (const item of local) {
      if (isDefault(item.binding.statement)) {
        lines.push(this.line(importClause({ typeOnly: only(item), name: item.binding.local }), this.file.path));
      } else if (!exported.has(item.binding.local)) {
        this.exports.add(item.binding.local);
      }
    }
    const all = plain.every(only);
    plain.forEach((item) => words.push(element(item.binding.local, null, !all && only(item))));
    if (words.length > 0) {
      lines.push(this.line(importClause({ typeOnly: all, named: words }), this.file.path));
    }
    return lines;
  }

  line(clause, path) {
    return moduleLine("import", clause, this.spell(path), this.style);
  }

  /** Spell an import of a file in the same folder the way this file spells its other relative imports. */
  spell(path) {
    const leaf = path.split("/").pop();
    const stem = leaf.replace(/\.[^.]+$/, "");
    const written = this.source.statements.filter((item) => item.moduleSpecifier && ts.isStringLiteralLike(item.moduleSpecifier)
      && item.moduleSpecifier.text.startsWith(".")).map((item) => /\.(js|jsx|mjs|cjs|ts|tsx|mts|cts)$/.exec(item.moduleSpecifier.text)?.[1]);
    const with_ = written.find(Boolean);
    if (!with_) {
      return `./${/\.(mjs|cjs)$/.test(leaf) || (written.length === 0 && /\.js$/.test(leaf)) ? leaf : stem}`;
    }
    const real = leaf.split(".").pop();
    const asJs = { ts: "js", tsx: "js", mts: "mjs", cts: "cjs" }[real] ?? real;
    return `./${stem}.${/^[mc]?tsx?$/.test(with_) ? real : asJs}`;
  }

  editOriginal() {
    const path = this.file.path;
    for (const member of this.moved) {
      const range = statementRange(this.source, member, false);
      this.edits.cut(path, cutRange(this.text, range.start, range.end));
    }
    const cuts = this.edits.merged(path);
    for (const edit of this.edits.byFile.get("inside") ?? []) {
      if (!cuts.some((cut) => edit.start >= cut.start && edit.end <= cut.end)) {
        this.edits.add(path, edit.start, edit.end, edit.text);
      }
    }
    for (const statement of this.lowered) {
      const range = statementRange(this.source, statement, false);
      this.edits.cut(path, cutRange(this.text, range.start, range.end));
    }
    this.extendLast();
    this.listMoved();
    this.callSuper();
    this.addExports();
    this.trimImports();
  }

  extendLast() {
    const last = this.parts[this.parts.length - 1];
    const clause = this.extendsClause();
    const words = `${last.name}${this.typeArgs()}`;
    if (clause) {
      this.edits.add(this.file.path, clause.types[0].getStart(this.source), clause.types[0].getEnd(), words);
      return;
    }
    const at = this.node.typeParameters ? this.text.indexOf(">", this.node.typeParameters.end) + 1 : this.node.name.getEnd();
    this.edits.add(this.file.path, at, at, ` extends ${words}`);
  }

  /**
   * Other code may hold only part of this class's type, such as Pick<Queue, "add">. A moved method says that `this` is the
   * whole class, so it couldn't be called through that part. One `declare` line for each public method puts its old type
   * back. The line only exists for the type checker, and shows a reader which methods live in the helpers.
   */
  listMoved() {
    if (!this.partial || !this.file.typed) {
      return;
    }
    const last = `${this.parts[this.parts.length - 1].name}${this.typeArgs()}`;
    const semicolon = this.style?.semicolon === false ? "" : ";";
    const lines = [...this.moving.keys()].filter((name) => this.canList(this.groups.get(name)))
      .map((name) => `  declare ${plain(name)}: OmitThisParameter<${last}['${plain(name)}']>${semicolon}`);
    if (lines.length === 0) {
      return;
    }
    const at = this.text.indexOf("{", (this.node.heritageClauses ?? this.node.typeParameters ?? { end: this.node.name.end }).end) + 1;
    const note = "  // These methods live in the helper files. Listed for the type checker, so code that uses part of this type still can.";
    this.edits.add(this.file.path, at, at, [``, note, ...lines, ``].join(this.nl));
    this.log.push({ method: this.name, why: "listed", before: "", after: `${lines.length} declare lines` });
  }

  /** A type with its own type parameters or several forms would lose them in OmitThisParameter, so it isn't listed. */
  canList(members) {
    const [first] = members;
    return members.length === 1 && !isHidden(first) && ts.isIdentifier(first.name) && !first.typeParameters
      && !(ts.getCombinedModifierFlags(first) & ts.ModifierFlags.Static);
  }

  /** A class that now extends something must call super() first in its constructor. The helpers have nothing to run. */
  callSuper() {
    const made = this.node.members.find((item) => ts.isConstructorDeclaration(item) && item.body);
    if (this.extendsClause() || !made) {
      return;
    }
    const at = made.body.getStart(this.source) + 1;
    const first = made.body.statements[0];
    const lineAt = first ? this.text.lastIndexOf("\n", first.getStart(this.source)) + 1 : -1;
    const indent = first ? this.text.slice(lineAt, first.getStart(this.source)) : "    ";
    const semicolon = this.style?.semicolon === false ? "" : ";";
    const words = /^\s*$/.test(indent) && this.text.slice(at, first?.getStart(this.source) ?? at).includes("\n")
      ? `${this.nl}${indent}super()${semicolon}` : ` super()${semicolon}`;
    this.edits.add(this.file.path, at, at, words);
    this.log.push({ method: `${this.name}.constructor`, why: "calls_super", before: "", after: "super()" });
  }

  addExports() {
    const done = new Set();
    for (const binding of this.file.bindings.values()) {
      if (this.exports.has(binding.local) && !done.has(binding.statement)) {
        done.add(binding.statement);
        const at = binding.statement.getStart(this.source);
        this.edits.add(this.file.path, at, at, "export ");
      }
    }
  }

  /** Drop the imports only moved methods used. The helpers import them now, so their modules still load. */
  trimImports() {
    const movedSet = new Set(this.moved);
    const left = new Set();
    const before = new Set();
    const collect = (node, into) => this.file.reads(node).forEach(({ binding }) => into.add(binding.name));
    const parents = new Set(this.parentNodes());
    for (const statement of this.source.statements.filter((item) => !ts.isImportDeclaration(item))) {
      collect(statement, before);
      if (statement !== this.node) {
        if (!this.lowered.has(statement) && !isPlainRequire(statement)) {
          collect(statement, left);
        }
        continue;
      }
      statement.members.filter((item) => !movedSet.has(item)).forEach((item) => collect(item, left));
      (statement.heritageClauses ?? []).flatMap((item) => [...item.types]).filter((item) => !parents.has(item))
        .forEach((item) => collect(item, left));
      [...(statement.typeParameters ?? []), ...(ts.getDecorators(statement) ?? [])].forEach((item) => collect(item, left));
    }
    const gone = (binding) => before.has(binding.name) && !left.has(binding.name);
    this.stillUsed = new Set([...left].map((name) => name.text));
    if (this.commonjs) {
      this.trimRequires(before, left);
      return;
    }
    for (const decl of this.source.statements.filter(ts.isImportDeclaration)) {
      this.trimImport(decl, [...this.file.bindings.values()].filter((item) => item.decl === decl), gone);
    }
  }

  /** Drop each require() only moved code used, as trimImports does for imports. */
  trimRequires(before, left) {
    for (const statement of this.source.statements.filter(isPlainRequire)) {
      const names = [...this.file.bindings.values()].filter((item) => item.statement === statement);
      const kept = names.filter((item) => left.has(item.name) || !before.has(item.name));
      if (kept.length === names.length) {
        continue;
      }
      const range = statementRange(this.source, statement, false);
      if (kept.length === 0) {
        this.edits.cut(this.file.path, cutRange(this.text, range.start, range.end));
      } else {
        const [line] = requireLine(statement, new Set(kept.map((item) => item.local)), this.source);
        this.edits.add(this.file.path, statement.getStart(this.source), statement.getEnd(), line);
      }
    }
  }

  trimImport(decl, bindings, gone) {
    const kept = bindings.filter((item) => !gone(item));
    if (kept.length === bindings.length) {
      return;
    }
    if (kept.length === 0) {
      const range = statementRange(this.source, decl, decl === this.source.statements[0]);
      this.edits.cut(this.file.path, cutRange(this.text, range.start, range.end));
      return;
    }
    const named = kept.filter((item) => item.form === "named").map((item) => item.element.getText(this.source));
    const clause = importClause({
      typeOnly: decl.importClause.isTypeOnly, name: kept.find((item) => item.form === "default")?.local ?? null,
      namespace: kept.find((item) => item.form === "namespace")?.local ?? null, named,
    });
    this.edits.add(this.file.path, decl.importClause.getStart(this.source), decl.importClause.getEnd(), wrap(clause, this.nl));
  }

  /** Load the helpers right before the class, where everything above it has already run. */
  withRequires(text, last) {
    const source = parse(this.file.path, text);
    const node = source.statements.find((item) => ts.isClassDeclaration(item) && item.name?.text === this.name);
    const lines = [];
    const used = this.loweredNames().filter((name) => this.stillUsed.has(name));
    if (used.length > 0) {
      lines.push(this.load(used.join(", "), this.shared));
    }
    lines.push(this.load(last.name, last.file));
    const loads = source.statements.filter((item) => isPlainRequire(item) && item.pos < node.pos);
    const at = loads.length > 0 ? statementRange(source, loads[loads.length - 1], false).end : statementRange(source, node, false).start;
    const block = lines.join(this.nl);
    return loads.length > 0 ? text.slice(0, at) + this.nl + block + text.slice(at) : `${text.slice(0, at)}${block}${this.nl}${this.nl}${text.slice(at)}`;
  }

  original() {
    const text = this.edits.apply(this.file.path, this.text);
    const last = this.parts[this.parts.length - 1];
    if (this.commonjs) {
      return this.withRequires(text, last);
    }
    const line = this.line(importClause({ named: [last.name] }), last.file);
    const point = importPoint(parse(this.file.path, text));
    const insert = point.after ? this.nl + line : line + this.nl + this.nl;
    return text.slice(0, point.position) + insert + text.slice(point.position);
  }
}

function isPlainRequire(statement) {
  return ts.isVariableStatement(statement) && statement.declarationList.declarations.every((item) => isRequire(item.initializer));
}

/** Copy a `const X = require(...)` line, keeping only the wanted names of a `{ A, B }` one. */
function requireLine(statement, wanted, source) {
  const word = statement.declarationList.getFirstToken(source).getText(source);
  return statement.declarationList.declarations.flatMap((item) => {
    if (ts.isIdentifier(item.name)) {
      return wanted.has(item.name.text) ? [`${word} ${item.getText(source)};`] : [];
    }
    const kept = item.name.elements.filter((element) => bindingIdentifiers(element.name).some((name) => wanted.has(name.text)));
    return kept.length === 0 ? [] : [`${word} { ${kept.map((element) => element.getText(source)).join(", ")} } = ${item.initializer.getText(source)};`];
  });
}

function wrap(clause, nl) {
  if (clause.length < 90 || !clause.includes("{")) {
    return clause;
  }
  const [head, rest] = [clause.slice(0, clause.indexOf("{")), clause.slice(clause.indexOf("{") + 1, clause.lastIndexOf("}"))];
  return `${head}{${nl}${rest.trim().split(/,\s*/).map((word) => `  ${word},`).join(nl)}${nl}}`;
}

/** Say whether a method reads its own object, so TypeScript has to be told what `this` is. */
export function needsThis(member) {
  if (member.parameters.some((item) => ts.isIdentifier(item.name) && item.name.text === "this")) {
    return false;
  }
  let found = false;
  walk(member, (node) => {
    found = found || node.kind === K.ThisKeyword || node.kind === K.ThisType;
  });
  return found;
}

/** Say whether a name sits where only the type checker reads it. */
function inType(id) {
  for (let node = id; node.parent; node = node.parent) {
    const parent = node.parent;
    if (ts.isExpressionWithTypeArguments(parent) && ts.isHeritageClause(parent.parent)) {
      return parent.expression !== node || parent.parent.token === K.ImplementsKeyword;
    }
    if (ts.isTypeNode(parent)) {
      return true;
    }
    if (ts.isExpression(parent) || ts.isStatement(parent) || ts.isClassElement(parent)) {
      return ts.isTypeNode(node);
    }
  }
  return false;
}
