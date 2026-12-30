/** Find the project file an import names and spell a new import of a moved file in the style of the old one. */
import path from "node:path";

const EXTENSIONS = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"];
// TypeScript lets `./user.js` name `user.ts`, as ES modules need the extension the built file will have.
const SWAPS = { ".js": [".ts", ".tsx"], ".jsx": [".tsx"], ".mjs": [".mts"], ".cjs": [".cts"] };
const RUNTIME = { ".ts": ".js", ".tsx": ".js", ".mts": ".mjs", ".cts": ".cjs" };

/**
 * Make a resolver over the project files, with `config` holding the root tsconfig or jsconfig `base` folder and
 * its `aliases`, a list of `[pattern, [targets]]` with the longest pattern first. Mirrors js_paths.py.
 */
export function makeResolver(files, config = {}) {
  return new Resolver(files, config);
}

class Resolver {
  constructor(files, config) {
    this.known = new Set(files);
    this.base = config.base ?? null;
    this.aliases = config.aliases ?? [];
  }

  /** Return `{file, written, alias}` for a project file, or null for a package or a file that is not code. */
  resolve(importer, specifier) {
    if (specifier.startsWith(".")) {
      const written = path.posix.normalize(path.posix.join(path.posix.dirname(importer), specifier));
      const file = this.fileOf(written);
      return file ? { file, written, alias: null } : null;
    }
    for (const [written, alias] of this.aliased(specifier)) {
      const file = this.fileOf(written);
      if (file) {
        return { file, written, alias };
      }
    }
    return null;
  }

  aliased(specifier) {
    const result = [];
    this.aliases.forEach(([pattern, targets], index) => {
      const star = starMatch(pattern, specifier);
      if (star !== null) {
        targets.forEach((target) => result.push([join(this.base ?? ".", target.replace("*", star)), { index }]));
      }
    });
    if (this.base !== null) {
      result.push([join(this.base, specifier), { index: -1 }]);
    }
    return result;
  }

  fileOf(written) {
    const extension = path.posix.extname(written);
    const stem = written.slice(0, written.length - extension.length);
    const candidates = [written, ...EXTENSIONS.map((item) => written + item)];
    candidates.push(...(SWAPS[extension] ?? []).map((swap) => stem + swap));
    candidates.push(...EXTENSIONS.map((item) => `${written}/index${item}`));
    return candidates.find((candidate) => this.known.has(candidate)) ?? null;
  }
}

function starMatch(pattern, specifier) {
  if (!pattern.includes("*")) {
    return pattern === specifier ? "" : null;
  }
  const [before, after] = [pattern.slice(0, pattern.indexOf("*")), pattern.slice(pattern.indexOf("*") + 1)];
  const fits = specifier.startsWith(before) && specifier.endsWith(after)
    && specifier.length >= before.length + after.length;
  return fits ? specifier.slice(before.length, specifier.length - after.length) : null;
}

function join(base, written) {
  return path.posix.normalize(path.posix.join(base, written));
}

/** Say how a written path named its file: with its own extension, none, the built extension, or as a folder. */
export function styleOf(written, file) {
  if (written === file) {
    return { kind: "exact" };
  }
  const extension = path.posix.extname(written);
  if (extension && file.startsWith(written.slice(0, written.length - extension.length) + ".")
      && (SWAPS[extension] ?? []).includes(path.posix.extname(file))) {
    return { kind: "runtime", extension };
  }
  return { kind: "bare" };
}

/** Return the path text that names `file` in a given style. */
function styled(file, style) {
  const extension = path.posix.extname(file);
  const stem = file.slice(0, file.length - extension.length);
  if (style.kind === "exact") {
    return file;
  }
  if (style.kind === "runtime") {
    const built = extension === ".tsx" && style.extension === ".jsx" ? ".jsx" : RUNTIME[extension] ?? extension;
    return stem + built;
  }
  return stem;
}

/** Return a relative specifier from `importer` to a path, always starting with `./` or `../`. */
export function relativeSpecifier(importer, written) {
  const relative = path.posix.relative(path.posix.dirname(importer), written);
  return relative.startsWith(".") ? relative : `./${relative}`;
}

/** Move a relative specifier written in `from` so it names the same path when written in `to`. */
export function rebase(specifier, from, to) {
  if (!specifier.startsWith(".")) {
    return specifier;
  }
  const written = path.posix.normalize(path.posix.join(path.posix.dirname(from), specifier));
  return relativeSpecifier(to, written);
}

/**
 * Spell an import of `file` from `importer`, keeping the way `old` was written: the same alias when one still
 * fits, a relative path when the old one was relative, and the same extension style. Returns null when no spelling
 * resolves back to `file`.
 */
export function respell(resolver, importer, old, file) {
  const style = styleOf(old.written, old.file);
  const tries = old.alias ? aliasSpellings(resolver, file, style, old.alias) : [];
  tries.push(relativeSpecifier(importer, styled(file, style)));
  if (style.kind !== "bare") {
    tries.push(relativeSpecifier(importer, styled(file, { kind: "bare" })));
  }
  return tries.find((specifier) => resolver.resolve(importer, specifier)?.file === file) ?? null;
}

function aliasSpellings(resolver, file, style, used) {
  const written = styled(file, style);
  const result = [];
  const order = [used.index, ...resolver.aliases.map((_, index) => index).filter((index) => index !== used.index)];
  for (const index of order) {
    if (index === -1) {
      continue;
    }
    const [pattern, targets] = resolver.aliases[index];
    for (const target of targets) {
      const star = starMatch(join(resolver.base ?? ".", target), written);
      if (star !== null && pattern.includes("*")) {
        result.push(pattern.replace("*", star));
      }
    }
  }
  if (resolver.base !== null && used.index === -1) {
    const relative = path.posix.relative(resolver.base, written);
    if (!relative.startsWith("..")) {
      result.push(relative);
    }
  }
  return result;
}

/** Return the house style for new imports in a file: the style of its first relative import of a code file. */
export function houseStyle(resolver, importer, specifiers) {
  for (const specifier of specifiers) {
    const found = specifier.startsWith(".") ? resolver.resolve(importer, specifier) : null;
    if (found) {
      return styleOf(found.written, found.file);
    }
  }
  return null;
}

/** Spell a relative import of `file` from `importer` in a house style. */
export function spellRelative(importer, file, style) {
  return relativeSpecifier(importer, styled(file, style ?? { kind: "bare" }));
}
