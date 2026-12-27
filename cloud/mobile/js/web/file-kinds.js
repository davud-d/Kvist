// Vendored from cloud/workspace/js/file-kinds.js (the web workspace). Keep in step by hand.
// What kind of file a path names, for its mark on a call and on a file card: a short label or a drawing, in the
// kind's own colour. Only a file no one would recognise keeps the plain paper icon. Pure data.

// kind: [label, extensions, the name said under the file's name]
const LANGUAGES = {
  rust: ["RS", "rs", "Rust"],
  python: ["PY", "py pyw pyi", "Python"],
  typescript: ["TS", "ts tsx mts cts", "TypeScript"],
  javascript: ["JS", "js jsx mjs cjs", "JavaScript"],
  html: ["HTML", "html htm", "HTML"],
  css: ["CSS", "css scss sass less", "CSS"],
  c: ["C", "c h", "C"],
  csharp: ["C#", "cs", "C#"],
  cpp: ["C++", "cpp cc cxx hpp hh hxx", "C++"],
  asm: ["ASM", "asm s nasm", "Assembly"],
  go: ["GO", "go", "Go"],
  java: ["JAVA", "java jar", "Java"],
  kotlin: ["KT", "kt kts", "Kotlin"],
  swift: ["SW", "swift", "Swift"],
  ruby: ["RB", "rb erb", "Ruby"],
  php: ["PHP", "php", "PHP"],
  shell: ["SH", "sh bash zsh fish ps1 bat cmd", "Shell"],
  sql: ["SQL", "sql", "SQL"],
  lua: ["LUA", "lua", "Lua"],
  dart: ["DART", "dart", "Dart"],
  scala: ["SC", "scala sbt", "Scala"],
  r: ["R", "r rmd", "R"],
  zig: ["ZIG", "zig", "Zig"],
  haskell: ["HS", "hs", "Haskell"],
  elixir: ["EX", "ex exs erl", "Elixir"],
  clojure: ["CLJ", "clj cljs edn", "Clojure"],
  perl: ["PL", "pl pm", "Perl"],
  vue: ["VUE", "vue", "Vue"],
  svelte: ["SV", "svelte", "Svelte"],
  notebook: ["NB", "ipynb", "Jupyter"],
  json: ["{ }", "json jsonc json5 jsonl", "JSON"],
  yaml: ["YML", "yaml yml", "YAML"],
  config: ["CFG", "toml ini cfg conf env properties", "Config"],
  xml: ["XML", "xml plist", "XML"],
  markdown: ["MD", "md mdx markdown rst", "Markdown"],
  text: ["TXT", "txt log", "TXT"],
  diff: ["±", "diff patch", "Diff"],
  lock: ["LOCK", "lock", "Lock"],
  pdf: ["PDF", "pdf", "PDF"],
  word: ["DOC", "doc docx odt rtf", "Word"],
  binary: ["BIN", "exe dll so dylib bin wasm o apk ipa", "Binary"],
};

// kind: [drawing, extensions, the i18n key of its name]
const DRAWN = {
  image: ["image", "png jpg jpeg gif webp bmp svg avif ico heic heif tif tiff psd", "image"],
  video: ["video", "mp4 mov mkv webm avi m4v", "video"],
  audio: ["audio", "mp3 wav ogg flac m4a aac opus mid midi", "audio"],
  archive: ["archive", "zip tar gz tgz bz2 xz 7z rar zst", "archive"],
  deck: ["slides", "ppt pptx odp key", "presentation"],
  sheet: ["table", "xls xlsx ods csv tsv", "spreadsheet"],
  database: ["database", "db sqlite sqlite3 parquet", "database"],
  font: ["font", "ttf otf woff woff2", "font"],
};

// Files known by their whole name.
const BY_NAME = {
  dockerfile: ["docker", "DKR", "Docker"],
  makefile: ["config", "MK", "Makefile"],
  "cmakelists.txt": ["config", "CM", "CMake"],
  ".gitignore": ["config", "GIT", "Git"],
  ".env": ["config", "ENV", "Config"],
};

const BY_EXTENSION = new Map();
for (const [kind, [label, extensions, name]] of Object.entries(LANGUAGES)) {
  for (const extension of extensions.split(" ")) BY_EXTENSION.set(extension, { kind, label, name });
}
for (const [kind, [glyph, extensions, word]] of Object.entries(DRAWN)) {
  for (const extension of extensions.split(" ")) BY_EXTENSION.set(extension, { kind, glyph, word });
}

// What an <img> can draw.
const SHOWABLE = /\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i;

/** {kind, label, name} for a file marked by letters, {kind, glyph, word} for a drawn one, null for any other. */
export function fileKind(path) {
  const name = String(path ?? "").split("/").pop().toLowerCase();
  if (Object.hasOwn(BY_NAME, name)) {
    const [kind, label, full] = BY_NAME[name];
    return { kind, label, name: full };
  }
  const dot = name.lastIndexOf(".");
  return dot > 0 ? BY_EXTENSION.get(name.slice(dot + 1)) ?? null : null;
}

export const isPicture = (path) => typeof path === "string" && SHOWABLE.test(path);

export const isDeck = (path) => typeof path === "string" && /\.(pptx?|odp)$/i.test(path);

/** The files a script made in this turn, as the machine found them (turn_end): decks and other documents. */
export const foundFiles = (ev) => [...[ev.presentations].flat().filter((path) => typeof path === "string" && isDeck(path)),
  ...[ev.documents].flat().filter((path) => typeof path === "string")];
