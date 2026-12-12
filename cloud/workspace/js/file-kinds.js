// What kind of file a path names, for the mark on a file card: a short label in the language's colour.
// Only languages people recognise by such a label; any other file keeps the plain file icon. Pure data.

const BY_EXTENSION = {
  rs: "rust",
  py: "python", pyw: "python", pyi: "python",
  ts: "typescript", tsx: "typescript", mts: "typescript", cts: "typescript",
  js: "javascript", jsx: "javascript", mjs: "javascript", cjs: "javascript",
  html: "html", htm: "html",
  css: "css",
  c: "c", h: "c",
  cs: "csharp",
  cpp: "cpp", cc: "cpp", cxx: "cpp", hpp: "cpp", hh: "cpp", hxx: "cpp",
  asm: "asm", s: "asm", nasm: "asm",
};

const LABELS = {
  rust: "RS", python: "PY", typescript: "TS", javascript: "JS", html: "HTML",
  css: "CSS", c: "C", csharp: "C#", cpp: "C++", asm: "ASM",
};

// The line under the file's name says the language in full; the mark already shows its short name.
const NAMES = {
  rust: "Rust", python: "Python", typescript: "TypeScript", javascript: "JavaScript", html: "HTML",
  css: "CSS", c: "C", csharp: "C#", cpp: "C++", asm: "Assembly",
};

/** {kind, label, name} for a known language, null for any other file. */
export function fileKind(path) {
  const name = String(path ?? "").split("/").pop();
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return null;
  const kind = BY_EXTENSION[name.slice(dot + 1).toLowerCase()];
  return kind ? { kind, label: LABELS[kind], name: NAMES[kind] } : null;
}

export const isDeck = (path) => typeof path === "string" && /\.(pptx?|odp)$/i.test(path);
