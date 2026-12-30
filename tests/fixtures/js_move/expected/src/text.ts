// Small helpers for text.

import { slug } from "./search.js";

export function title(text: string): string {
  return slug(text).toUpperCase();
}

// Names that moved to other modules. Old imports still find them here.
export { slug } from "./search.js";
