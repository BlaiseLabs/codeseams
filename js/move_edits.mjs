/** Edit file text by ranges, so everything a move does not touch keeps its bytes, and write new import lines. */
import { lineStart } from "./move_source.mjs";

/** Text changes per file, made on the original text and applied together from the end backwards. */
export class Edits {
  constructor() {
    this.byFile = new Map();
    this.cuts = new Map();
  }

  /** Remove a range. Ranges that touch or overlap merge into one. */
  cut(path, range) {
    if (!this.cuts.has(path)) {
      this.cuts.set(path, []);
    }
    this.cuts.get(path).push(range);
  }

  add(path, start, end, text) {
    if (!this.byFile.has(path)) {
      this.byFile.set(path, []);
    }
    this.byFile.get(path).push({ start, end, text, order: this.byFile.get(path).length });
  }

  has(path) {
    return this.byFile.has(path) || this.cuts.has(path);
  }

  merged(path) {
    const ranges = [...(this.cuts.get(path) ?? [])].sort((a, b) => a.start - b.start);
    const result = [];
    for (const range of ranges) {
      const last = result[result.length - 1];
      if (last && range.start <= last.end) {
        last.end = Math.max(last.end, range.end);
      } else {
        result.push({ ...range });
      }
    }
    return result.map((range, order) => ({ ...range, text: "", order: -1 - order }));
  }

  /** Apply one file's edits. Two edits that overlap mean the mover made a mistake, so it stops. */
  apply(path, text) {
    const edits = [...(this.byFile.get(path) ?? []), ...this.merged(path)].sort((a, b) => b.start - a.start || b.end - a.end
      || b.order - a.order);
    let result = text;
    let limit = text.length;
    for (const edit of edits) {
      if (edit.end > limit) {
        throw new Error(`overlapping edits in ${path} at ${edit.start}`);
      }
      result = result.slice(0, edit.start) + edit.text + result.slice(edit.end);
      limit = edit.start;
    }
    return result;
  }
}

/**
 * Widen a statement's range to whole lines, so cutting it leaves no empty indent behind. When a blank line sits on
 * each side, one of them goes too. A cut that reaches the end of the file takes the blank lines before it.
 */
export function cutRange(text, start, end) {
  let from = lineStart(text, start);
  let to = lineEndAfter(text, end);
  if (text.slice(from, start).trim() !== "" || text.slice(end, to).trim() !== "") {
    return { start, end };
  }
  if (text.slice(to).trim() === "") {
    while (from > 0 && isBlankLineBefore(text, from)) {
      from = lineStart(text, from - 1);
    }
    return { start: from, end: text.length };
  }
  if ((from === 0 || isBlankLineBefore(text, from)) && isBlankLineAt(text, to)) {
    to = lineEndAfter(text, to);
  }
  return { start: from, end: to };
}

function lineEndAfter(text, position) {
  const found = text.indexOf("\n", position);
  return found === -1 ? text.length : found + 1;
}

function isBlankLineAt(text, position) {
  const end = text.indexOf("\n", position);
  return end !== -1 && text.slice(position, end).trim() === "";
}

function isBlankLineBefore(text, position) {
  return position > 0 && text.slice(lineStart(text, position - 1), position).trim() === "";
}

/** Write a brace list of import or export elements, one line each when the old list was on several lines. */
export function braces(node, texts, source, nl) {
  const old = node.getText(source);
  if (!old.includes("\n")) {
    const pad = /^\{\s/.test(old) ? " " : "";
    return `{${pad}${texts.join(", ")}${pad}}`;
  }
  const first = node.elements[0];
  const indent = source.text.slice(lineStart(source.text, first.getStart(source)), first.getStart(source));
  const closing = source.text.slice(lineStart(source.text, node.getEnd() - 1), node.getEnd() - 1);
  return `{${nl}${texts.map((text) => `${indent}${text},`).join(nl)}${nl}${closing}}`;
}

/** Write one import or export line in a file's quote and semicolon style. */
export function moduleLine(keyword, clause, specifier, style) {
  const quote = style?.quote ?? '"';
  const end = style && !style.semicolon ? "" : ";";
  return `${keyword} ${clause} from ${quote}${specifier}${quote}${end}`;
}

/** Write the clause of an import: `type`, the default name, the namespace and the brace list, as given. */
export function importClause({ typeOnly = false, name = null, namespace = null, named = [] }) {
  const parts = [];
  if (name) {
    parts.push(name);
  }
  if (namespace) {
    parts.push(`* as ${namespace}`);
  }
  if (named.length > 0) {
    parts.push(`{ ${named.join(", ")} }`);
  }
  return `${typeOnly ? "type " : ""}${parts.join(", ")}`;
}

/** Write a name for an import or export list, with an inline `type` for a type in a TypeScript file. */
export function element(name, local, type) {
  const base = local && local !== name ? `${name} as ${local}` : name;
  return type ? `type ${base}` : base;
}
