// Small helpers for text.

export function slug(text: string): string {
  return text.trim().toLowerCase().replace(/\s+/g, "-");
}

export function title(text: string): string {
  return slug(text).toUpperCase();
}
