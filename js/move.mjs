/** Move one plan module's JavaScript and TypeScript definitions into its file and rewrite every import of them. */
import path from "node:path";
import { ts } from "ts-morph";
import { Edits, braces, cutRange, element, importClause, moduleLine } from "./move_edits.mjs";
import { guardFile } from "./move_guard.mjs";
import { analyzeSource } from "./move_analyze.mjs";
import {
  MOVED_NOTE, MoveProblem, bindSources, bindingsOf, checkParsed, exportedLocals, hasJsx, importPoint, importStyle, isDefault,
  isExported, isTypeOnly, lineOf, newlineOf, parse, statementRange,
} from "./move_source.mjs";
import { houseStyle, makeResolver, rebase, respell, spellRelative } from "./resolve.mjs";

const TS_FILE = /\.(ts|tsx|mts|cts)$/;
const NO_JSX = /\.(ts|mts|cts)$/;
const FORM_ORDER = { equals: 0, default: 1, namespace: 2, named: 3 };

/**
 * Answer a move request: `files` holds every JS and TS file as `{path, text}`, `config` the alias settings,
 * `move` the module's `target`, `purpose` and `sources` as `[path, [names]]`, and `checked` the files trusted to
 * load modules by runtime names. Returns the new text of every changed file, or a `problem` when it must stop.
 */
export function moveModule(request) {
  try {
    return { files: new Mover(request).run() };
  } catch (error) {
    if (error instanceof MoveProblem) {
      return { problem: error.message };
    }
    throw error;
  }
}

class Mover {
  constructor({ files, config, move, checked }) {
    this.texts = new Map(files.map((file) => [file.path, file.text]));
    this.move = move;
    this.target = move.target;
    this.checked = new Set(checked ?? []);
    this.resolver = makeResolver([...this.texts.keys(), this.target], config ?? {});
    this.moved = new Map(move.sources.map(([source, names]) => [source, new Set(names)]));
    this.edits = new Edits();
    this.sources = new Map();
    this.parsed = new Map();
    this.newImports = new Map();
    this.appended = new Map();
  }

  run() {
    this.checkTarget();
    const bound = bindSources(new Map([...this.moved.keys()].map((file) => [file, this.textOf(file)])));
    for (const [file, names] of this.moved) {
      this.sources.set(file, analyzeSource(file, bound, names));
    }
    this.checkNames();
    for (const file of this.candidates()) {
      const source = this.sources.get(file)?.source ?? parse(file, this.texts.get(file));
      checkParsed(file, source);
      guardFile(file, source, this.resolver, this.moved, this.checked);
      this.parsed.set(file, source);
    }
    this.plan = this.planTarget();
    if (this.parsed.has(this.target)) {
      this.rewriteImports(this.target, this.parsed.get(this.target));
    }
    for (const [file, source] of this.parsed) {
      if (file !== this.target) {
        this.rewriteImports(file, source);
      }
    }
    this.sources.forEach((source) => this.editSource(source));
    return this.finish(this.buildTarget());
  }

  textOf(file) {
    if (!this.texts.has(file)) {
      throw new MoveProblem(`${file} is not a JavaScript or TypeScript file git tracks, so nothing can move out of it.`);
    }
    return this.texts.get(file);
  }

  checkTarget() {
    for (const file of this.moved.keys()) {
      if (TS_FILE.test(file) && !TS_FILE.test(this.target)) {
        throw new MoveProblem(`${file} is TypeScript and the module file ${this.target} is JavaScript, so its code `
          + "cannot move there.");
      }
    }
    const stem = this.target.replace(/\.[^./]+$/, "");
    if (!this.texts.has(this.target) && [...this.texts.keys()].some((file) => file.startsWith(`${stem}/`))) {
      throw new MoveProblem(`${this.target} would sit next to the folder ${stem} with the same name, and imports of `
        + "that folder would start to find the new file.");
    }
  }

  checkNames() {
    const seen = new Map();
    for (const [file, names] of this.moved) {
      for (const name of names) {
        if (seen.has(name)) {
          throw new MoveProblem(`${name} is defined in ${seen.get(name)} and in ${file}, and one file cannot hold both.`);
        }
        seen.set(name, file);
      }
    }
    const jsx = [...this.sources.values()].some((source) => source.statements.some(hasJsx));
    if (jsx && NO_JSX.test(this.target)) {
      throw new MoveProblem(`The moved code holds JSX, and the module file ${this.target} cannot hold JSX.`);
    }
  }

  /** Return the files that could refer to a moved name, so the rest are never parsed. */
  candidates() {
    const words = new Set(["import(", "require("]);
    for (const [file, names] of this.moved) {
      const stem = path.posix.basename(file).replace(/\.[^.]+$/, "");
      words.add(stem === "index" ? path.posix.basename(path.posix.dirname(file)) : stem);
      names.forEach((name) => words.add(name));
    }
    return [...this.texts.keys()].sort().filter((file) => file === this.target || this.moved.has(file)
      || [...words].some((word) => this.texts.get(file).includes(word)));
  }

  /** Work out what the module file needs: imports for the moved code, names it must export, and names it holds. */
  planTarget() {
    const existing = this.parsed.get(this.target) ?? null;
    const held = new Map();
    for (const statement of existing?.statements ?? []) {
      bindingsOf(statement).forEach((binding) => held.set(binding.local, binding));
    }
    const plan = { existing, held, mustExport: new Set(), needs: new Map(), stays: new Map() };
    for (const source of this.sources.values()) {
      this.checkHeld(source, held);
      source.inner.forEach((reference) => this.need(source, reference, plan));
      source.outer.filter(({ binding }) => binding.kind === "def" && source.movedSet.has(binding.statement))
        .forEach(({ binding }) => plan.mustExport.add(binding.local));
    }
    return plan;
  }

  checkHeld(source, held) {
    for (const name of this.moved.get(source.path)) {
      const binding = held.get(name);
      if (binding && !this.importsMoved(this.target, binding, name)) {
        throw new MoveProblem(`${this.target} already has its own ${name}.`);
      }
    }
  }

  /** Say whether an import binding in `file` brings in `name` from a file it moves out of. */
  importsMoved(file, binding, name) {
    if (binding.kind !== "import" || binding.form !== "named" || binding.imported !== name) {
      return false;
    }
    const found = this.resolver.resolve(file, binding.spec);
    return Boolean(found && this.moved.get(found.file)?.has(name));
  }

  need(source, { id, binding }, plan) {
    const line = lineOf(source.source, id.getStart(source.source));
    if (binding.kind === "def") {
      if (!source.movedSet.has(binding.statement)) {
        this.needStay(source, binding, plan, line);
      }
      return;
    }
    if (binding.kind === "require" || binding.spec === null) {
      throw new MoveProblem(`${source.path} line ${line} uses ${binding.local}, which comes from require(). The mover `
        + "does not move CommonJS code yet.");
    }
    const found = this.resolver.resolve(source.path, binding.spec);
    if (found?.file === this.target || (found && this.moved.get(found.file)?.has(binding.imported))) {
      if (binding.form !== "named" || binding.local !== binding.imported) {
        throw new MoveProblem(`${source.path} line ${line} uses ${binding.imported ?? binding.spec} as `
          + `${binding.local}, and the mover cannot give it its own name in ${this.target}.`);
      }
      return;
    }
    this.needImport(source, binding, found, plan);
  }

  needImport(source, binding, found, plan) {
    const spec = rebase(binding.spec, source.path, this.target);
    const key = `${binding.form}|${found ? found.file : spec}|${binding.imported ?? ""}`;
    const prior = plan.needs.get(binding.local);
    if (prior && prior.key !== key) {
      throw new MoveProblem(`The moved code uses two different things named ${binding.local}, so they cannot share `
        + `${this.target}.`);
    }
    this.checkFree(binding.local, key, plan);
    if (prior) {
      prior.typeOnly = prior.typeOnly && binding.typeOnly;
      return;
    }
    const order = [[...this.moved.keys()].indexOf(source.path), binding.decl.pos];
    plan.needs.set(binding.local, { key, spec, binding, typeOnly: binding.typeOnly, order });
  }

  /** Stop when the module file already binds a name the moved code needs for something else. */
  checkFree(local, key, plan) {
    const moving = [...this.moved.values()].some((names) => names.has(local));
    const held = plan.held.get(local);
    if (moving) {
      throw new MoveProblem(`The moved code uses two different things named ${local}, so they cannot share `
        + `${this.target}.`);
    }
    if (held && this.keyOf(this.target, held) !== key) {
      throw new MoveProblem(`${this.target} already has its own ${local}.`);
    }
  }

  keyOf(file, binding) {
    if (binding.kind !== "import") {
      return null;
    }
    const found = this.resolver.resolve(file, binding.spec);
    return `${binding.form}|${found ? found.file : binding.spec}|${binding.imported ?? ""}`;
  }

  needStay(source, binding, plan, line) {
    const key = `named|${source.path}|${binding.local}`;
    if (!plan.stays.has(source.path)) {
      plan.stays.set(source.path, new Map());
    }
    const stays = plan.stays.get(source.path);
    if (stays.has(binding.local)) {
      return;
    }
    if (plan.held.has(binding.local) && this.keyOf(this.target, plan.held.get(binding.local)) === key) {
      stays.set(binding.local, { binding, present: true });
      return;
    }
    if (plan.needs.has(binding.local) || [...this.moved.values()].some((names) => names.has(binding.local))) {
      throw new MoveProblem(`${source.path} line ${line} uses ${binding.local}, which stays, and the moved code has `
        + "another thing with that name.");
    }
    this.checkFree(binding.local, key, plan);
    stays.set(binding.local, { binding, present: false });
  }

  rewriteImports(file, source) {
    for (const statement of source.statements) {
      if (ts.isImportDeclaration(statement)) {
        this.rewriteImport(file, source, statement);
      } else if (ts.isExportDeclaration(statement) && statement.moduleSpecifier) {
        this.rewriteExport(file, source, statement);
      }
    }
  }

  fate(file, binding, movedHere) {
    if (file === this.target && movedHere) {
      if (binding.local !== binding.imported) {
        throw new MoveProblem(`${file} imports ${binding.imported} as ${binding.local}, and ${binding.imported} moves `
          + "into that file under its own name.");
      }
      return "drop";
    }
    const source = this.sources.get(file);
    if (source && source.innerNames.has(binding.name) && !source.outerNames.has(binding.name)) {
      return "drop";
    }
    return movedHere ? "repoint" : "keep";
  }

  rewriteImport(file, source, decl) {
    const clause = decl.importClause;
    if (!clause || !ts.isStringLiteralLike(decl.moduleSpecifier)) {
      return;
    }
    const found = this.resolver.resolve(file, decl.moduleSpecifier.text);
    const names = found ? this.moved.get(found.file) : undefined;
    const parts = bindingsOf(decl).map((binding) => ({
      binding, fate: this.fate(file, binding, Boolean(names) && binding.form === "named" && names.has(binding.imported)),
    }));
    const kept = parts.filter((part) => part.fate === "keep");
    const repoint = parts.filter((part) => part.fate === "repoint");
    if (kept.length === parts.length) {
      return;
    }
    if (kept.length === 0 && repoint.length === 0) {
      this.cutStatement(file, source, decl);
      return;
    }
    const spec = repoint.length > 0 ? this.respellTo(file, decl.moduleSpecifier.text, found) : null;
    if (kept.length === 0) {
      this.replaceSpecifier(file, source, decl.moduleSpecifier, spec);
      if (repoint.length !== parts.length) {
        this.replaceBraces(file, source, clause.namedBindings, repoint.map((part) => part.binding.element));
      }
      return;
    }
    this.replaceClause(file, source, clause, kept.map((part) => part.binding));
    if (repoint.length > 0) {
      const named = repoint.map((part) => part.binding.element.getText(source));
      this.addAfter(file, source, decl,
        moduleLine("import", importClause({ typeOnly: clause.isTypeOnly, named }), spec, this.styleOf(source)));
    }
  }

  rewriteExport(file, source, decl) {
    const found = ts.isStringLiteralLike(decl.moduleSpecifier)
      ? this.resolver.resolve(file, decl.moduleSpecifier.text) : null;
    const names = found ? this.moved.get(found.file) : undefined;
    const clause = decl.exportClause;
    if (!names || (clause && ts.isNamespaceExport(clause))) {
      return;
    }
    if (!clause) {
      this.rewriteStar(file, source, decl, found);
      return;
    }
    const moving = clause.elements.filter((item) => names.has((item.propertyName ?? item.name).text));
    const kept = clause.elements.filter((item) => !moving.includes(item));
    if (moving.length === 0) {
      return;
    }
    if (file === this.target) {
      this.exportHere(file, source, decl, moving, kept);
      return;
    }
    const spec = this.respellTo(file, decl.moduleSpecifier.text, found);
    if (kept.length === 0) {
      this.replaceSpecifier(file, source, decl.moduleSpecifier, spec);
      return;
    }
    this.replaceBraces(file, source, clause, kept);
    const listed = `${decl.isTypeOnly ? "type " : ""}{ ${moving.map((item) => item.getText(source)).join(", ")} }`;
    this.addAfter(file, source, decl, moduleLine("export", listed, spec, this.styleOf(source)));
  }

  /** The module file re-exported a name that now moves into it, so it exports the moved definition itself. */
  exportHere(file, source, decl, moving, kept) {
    for (const item of moving) {
      if ((item.propertyName ?? item.name).text !== item.name.text) {
        throw new MoveProblem(`${file} re-exports ${item.propertyName.text} as ${item.name.text}, and that name moves `
          + "into the same file.");
      }
      this.plan.mustExport.add(item.name.text);
    }
    if (kept.length === 0) {
      this.cutStatement(file, source, decl);
    } else {
      this.replaceBraces(file, source, decl.exportClause, kept);
    }
  }

  /**
   * Point `export * from` at the module file. The barrel keeps its old line while the old file still exports
   * names of its own, and gets `export *` from the new file only when that adds no name it did not export before.
   */
  rewriteStar(file, source, decl, found) {
    const origin = this.sources.get(found.file);
    if (file === this.target || !origin) {
      return;
    }
    const own = starNames(origin.source);
    const moving = [...this.moved.get(found.file)].filter((name) => own.names.has(name));
    if (moving.length === 0) {
      return;
    }
    const left = own.open || [...own.names].some((name) => !this.moved.get(found.file).has(name));
    const spec = this.respellTo(file, decl.moduleSpecifier.text, found);
    const after = this.targetExports();
    const exact = after !== null && [...after].every((name) => own.names.has(name));
    const typed = TS_FILE.test(file);
    const listed = `{ ${moving.map((name) => element(name, null, typed && this.isTypeName(name))).join(", ")} }`;
    const line = moduleLine("export", exact ? "*" : listed, spec, this.styleOf(source));
    if (left) {
      this.addAfter(file, source, decl, line);
    } else if (exact) {
      this.replaceSpecifier(file, source, decl.moduleSpecifier, spec);
    } else {
      this.edits.add(file, decl.getStart(source), decl.getEnd(), line);
    }
  }

  /** Return the names the module file exports after the move, or null when an `export *` leaves them open. */
  targetExports() {
    const names = new Set();
    for (const statement of this.plan.existing?.statements ?? []) {
      const own = starNames({ statements: [statement] });
      if (own.open) {
        return null;
      }
      own.names.forEach((name) => names.add(name));
    }
    for (const source of this.sources.values()) {
      for (const statement of source.statements) {
        const locals = bindingsOf(statement).map((binding) => binding.local);
        if (isExported(statement) || locals.some((name) => this.plan.mustExport.has(name))) {
          locals.forEach((name) => names.add(name));
        }
      }
    }
    return names;
  }

  isTypeName(name) {
    for (const source of this.sources.values()) {
      const statement = source.statements.find((item) => bindingsOf(item).some((binding) => binding.local === name));
      if (statement) {
        return isTypeOnly(statement);
      }
    }
    return false;
  }

  respellTo(file, old, found) {
    const spec = respell(this.resolver, file, found, this.target);
    if (spec === null) {
      throw new MoveProblem(`${file} imports ${found.file} as "${old}", and the mover found no way to write an import `
        + `of ${this.target} from there.`);
    }
    return spec;
  }

  cutStatement(file, source, statement) {
    const range = statementRange(source, statement, statement === source.statements[0]);
    this.edits.cut(file, cutRange(source.text, range.start, range.end));
  }

  replaceSpecifier(file, source, literal, spec) {
    this.edits.add(file, literal.getStart(source) + 1, literal.getEnd() - 1, spec);
  }

  replaceBraces(file, source, node, elements) {
    const texts = elements.map((item) => item.getText(source));
    this.edits.add(file, node.getStart(source), node.getEnd(), braces(node, texts, source, newlineOf(source.text)));
  }

  replaceClause(file, source, clause, bindings) {
    const parts = [];
    const name = bindings.find((binding) => binding.form === "default");
    const space = bindings.find((binding) => binding.form === "namespace");
    const named = bindings.filter((binding) => binding.form === "named").map((binding) => binding.element.getText(source));
    if (name) {
      parts.push(name.local);
    }
    if (space) {
      parts.push(`* as ${space.local}`);
    }
    if (named.length > 0) {
      parts.push(braces(clause.namedBindings, named, source, newlineOf(source.text)));
    }
    const text = `${clause.isTypeOnly ? "type " : ""}${parts.join(", ")}`;
    this.edits.add(file, clause.getStart(source), clause.getEnd(), text);
  }

  addAfter(file, source, statement, line) {
    const end = statementRange(source, statement, false).end;
    this.edits.add(file, end, end, newlineOf(source.text) + line);
  }

  /** Spell a relative import from one file of another, in the style the importing file already uses. */
  specTo(from, file) {
    const source = this.parsed.get(from);
    const written = (source?.statements ?? []).filter((statement) => statement.moduleSpecifier
      && ts.isStringLiteralLike(statement.moduleSpecifier)).map((statement) => statement.moduleSpecifier.text);
    const style = houseStyle(this.resolver, from, written) ?? this.projectStyle();
    const spec = spellRelative(from, file, style);
    return this.resolver.resolve(from, spec)?.file === file ? spec : spellRelative(from, file, null);
  }

  projectStyle() {
    for (const [file, source] of this.parsed) {
      const written = source.statements.filter((statement) => statement.moduleSpecifier
        && ts.isStringLiteralLike(statement.moduleSpecifier)).map((statement) => statement.moduleSpecifier.text);
      const style = houseStyle(this.resolver, file, written);
      if (style) {
        return style;
      }
    }
    return null;
  }

  /** Cut the moved code out of a source file, import what stays behind still uses and re-export what was exported. */
  editSource(origin) {
    const { source, path: file } = origin;
    for (const statement of origin.statements) {
      this.cutStatement(file, source, statement);
    }
    const typed = TS_FILE.test(file);
    const spec = this.specTo(file, this.target);
    const style = this.styleOf(source);
    const used = [...new Map(origin.outer.filter(({ binding }) => binding.kind === "def"
      && origin.movedSet.has(binding.statement)).map(({ binding }) => [binding.local, binding])).values()];
    if (used.length > 0) {
      const named = used.map((binding) => element(binding.local, null, typed && isTypeOnly(binding.statement)));
      this.addImport(file, moduleLine("import", importClause({ named }), spec, style));
    }
    const exported = origin.statements.filter((statement) => isExported(statement)).flatMap((statement) => bindingsOf(
      statement).map((binding) => element(binding.local, null, typed && isTypeOnly(statement))));
    if (exported.length > 0) {
      const line = moduleLine("export", `{ ${exported.join(", ")} }`, spec, style);
      this.appended.set(file, endsWithNote(source.text) ? { lines: [line], join: true } : { lines: [MOVED_NOTE, line] });
    }
    this.exportStays(origin);
  }

  /** Put `export` on the definitions that stay behind and that the moved code now imports. */
  exportStays(origin) {
    const exported = exportedLocals(origin.source);
    for (const { binding } of this.plan.stays.get(origin.path)?.values() ?? []) {
      if (!exported.has(binding.local) && !isDefault(binding.statement)) {
        exported.add(binding.local);
        bindingsOf(binding.statement).forEach((item) => exported.add(item.local));
        const at = keywordStart(origin.source, binding.statement);
        this.edits.add(origin.path, at, at, "export ");
      }
    }
  }

  addImport(file, line) {
    if (!this.newImports.has(file)) {
      this.newImports.set(file, []);
    }
    this.newImports.get(file).push(line);
  }

  /**
   * Return the moved code's text, each statement with its comments, exported when something imports it. Its line
   * endings become the module file's, as the Python mover does. Template literals read CRLF as LF, so no value changes.
   */
  movedTexts() {
    const nl = newlineOf((this.plan.existing ?? this.sources.values().next().value.source).text);
    const result = [];
    for (const origin of this.sources.values()) {
      for (const statement of origin.statements) {
        const range = statementRange(origin.source, statement, statement === origin.source.statements[0]);
        const text = origin.source.text.slice(range.start, range.end);
        const locals = bindingsOf(statement).map((binding) => binding.local);
        const needed = !isExported(statement) && locals.some((name) => this.plan.mustExport.has(name));
        const offset = keywordStart(origin.source, statement) - range.start;
        const written = needed ? `${text.slice(0, offset)}export ${text.slice(offset)}` : text;
        result.push(written.replace(/\r?\n/g, nl));
      }
    }
    return result;
  }

  /** Return the import lines the module file needs, in the order the source files had them. */
  targetLines() {
    const typed = TS_FILE.test(this.target);
    const groups = new Map();
    const needs = [...this.plan.needs.entries()].sort(([, a], [, b]) => a.order[0] - b.order[0]
      || a.order[1] - b.order[1] || FORM_ORDER[a.binding.form] - FORM_ORDER[b.binding.form]);
    for (const [local, need] of needs) {
      if (this.plan.held.has(local)) {
        continue;
      }
      const { form, imported } = need.binding;
      const key = form === "named" ? `named|${need.spec}` : `${form}|${need.spec}|${local}`;
      if (!groups.has(key)) {
        groups.set(key, { form, spec: need.spec, local, typeOnly: need.typeOnly, named: [] });
      }
      groups.get(key).named.push(element(imported, local, typed && need.typeOnly));
    }
    const lines = [...groups.values()].map((group) => this.needLine(group));
    for (const [file, stays] of this.plan.stays) {
      lines.push(...this.stayLines(file, [...stays.values()].filter((stay) => !stay.present), typed));
    }
    return lines;
  }

  needLine({ form, spec, local, typeOnly, named }) {
    const style = this.style();
    if (form === "equals") {
      const quote = style?.quote ?? '"';
      return `import ${local} = require(${quote}${spec}${quote})${style && !style.semicolon ? "" : ";"}`;
    }
    if (form === "named") {
      return moduleLine("import", importClause({ named }), spec, style);
    }
    const clause = form === "default" ? { name: local } : { namespace: local };
    return moduleLine("import", importClause({ ...clause, typeOnly }), spec, style);
  }

  stayLines(file, stays, typed) {
    if (stays.length === 0) {
      return [];
    }
    const spec = this.specTo(this.target, file);
    const defaults = stays.filter(({ binding }) => isDefault(binding.statement));
    const named = stays.filter((stay) => !defaults.includes(stay))
      .map(({ binding }) => element(binding.local, null, typed && isTypeOnly(binding.statement)));
    const lines = defaults.map(({ binding }) => moduleLine("import", binding.local, spec, this.style()));
    if (named.length > 0) {
      lines.push(moduleLine("import", importClause({ named }), spec, this.style()));
    }
    return lines;
  }

  /** Return the quote and semicolon style for new lines in the module file. */
  style() {
    return this.plan.existing ? this.styleOf(this.plan.existing) : this.styleOf(this.sources.values().next().value.source);
  }

  /** Return a file's own import style, or the first one the project's files show when it has no imports. */
  styleOf(source) {
    const own = importStyle(source);
    if (own) {
      return own;
    }
    for (const other of this.parsed.values()) {
      const found = importStyle(other);
      if (found) {
        return found;
      }
    }
    return null;
  }

  /** Return the new module file's text, or add the moved code to the end of the existing one. */
  buildTarget() {
    const texts = this.movedTexts();
    const lines = this.targetLines();
    if (this.plan.existing) {
      lines.forEach((line) => this.addImport(this.target, line));
      this.appended.set(this.target, { lines: [texts.join(newlineOf(this.plan.existing.text).repeat(2))] });
      return null;
    }
    const nl = newlineOf(this.sources.values().next().value.source.text);
    const header = (this.move.purpose ?? "").trim().split(/\r?\n/).filter(Boolean).map((line) => `// ${line.trim()}`);
    const blocks = [header.join(nl), lines.join(nl), texts.join(nl + nl)].filter(Boolean);
    return blocks.join(nl + nl) + nl;
  }

  /** Apply every edit, then add new imports after each file's imports and new code at its end. */
  finish(created) {
    const result = {};
    const touched = new Set([...this.edits.byFile.keys(), ...this.edits.cuts.keys(), ...this.newImports.keys(),
      ...this.appended.keys()]);
    for (const file of [...touched].sort()) {
      const before = this.texts.get(file);
      let text = this.edits.apply(file, before);
      text = withImports(file, text, this.newImports.get(file) ?? [], newlineOf(before));
      text = withTail(text, this.appended.get(file), newlineOf(before));
      if (text !== before) {
        result[file] = text;
      }
    }
    if (created !== null) {
      result[this.target] = created;
    }
    for (const [file, text] of Object.entries(result)) {
      const after = parse(file, text);
      const problems = after.parseDiagnostics ?? [];
      if (problems.length > 0) {
        throw new MoveProblem(`After the move ${file} would not parse at line ${lineOf(after, problems[0].start ?? 0)}, `
          + "so the mover stopped. The module file may need another suffix.");
      }
    }
    return result;
  }
}

function withImports(file, text, lines, nl) {
  if (lines.length === 0) {
    return text;
  }
  const point = importPoint(parse(file, text));
  const block = lines.join(nl);
  const insert = point.after ? nl + block : block + nl + nl;
  return text.slice(0, point.position) + insert + text.slice(point.position);
}

/** Add lines at the end of a file after one blank line, or right under the re-exports a move left there before. */
function withTail(text, tail, nl) {
  if (!tail) {
    return text;
  }
  const block = tail.lines.join(nl) + nl;
  if (text.trim() === "") {
    return block;
  }
  if (tail.join) {
    return text.trimEnd() + nl + block;
  }
  return text + (text.endsWith("\n") ? nl : nl + nl) + block;
}

/** Say whether a file ends with the re-exports an earlier move left, so a new one joins them. */
function endsWithNote(text) {
  const at = text.lastIndexOf(MOVED_NOTE);
  return at !== -1 && text.slice(at + MOVED_NOTE.length).split(/\r?\n/)
    .every((line) => line.trim() === "" || /^export (type )?\{[^}]*\} from /.test(line.trim()));
}

/** Return the names a file exports itself, leaving out default, and whether an `export *` leaves the list open. */
function starNames(source) {
  const names = new Set();
  let open = false;
  for (const statement of source.statements) {
    if (isExported(statement) && !isDefault(statement)) {
      bindingsOf(statement).forEach((binding) => names.add(binding.local));
    } else if (ts.isExportDeclaration(statement)) {
      const clause = statement.exportClause;
      if (!clause) {
        open = true;
      } else if (ts.isNamespaceExport(clause)) {
        names.add(clause.name.text);
      } else {
        clause.elements.filter((item) => item.name.text !== "default").forEach((item) => names.add(item.name.text));
      }
    }
  }
  return { names, open };
}

/** Return where `export` goes on a statement: after its decorators, at its first keyword. */
function keywordStart(source, statement) {
  const decorators = ts.canHaveDecorators(statement) ? ts.getDecorators(statement) ?? [] : [];
  if (decorators.length === 0) {
    return statement.getStart(source);
  }
  return ts.skipTrivia(source.text, decorators[decorators.length - 1].getEnd());
}
