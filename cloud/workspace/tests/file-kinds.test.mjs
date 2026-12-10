// The language mark of a file card, read from the path's extension. No DOM.
import assert from "node:assert/strict";
import test from "node:test";

import { fileKind } from "../js/file-kinds.js";

test("each language the cards mark is told by its extensions", () => {
  const labels = Object.fromEntries(["src/main.rs", "app.py", "a.tsx", "b.mjs", "index.HTM", "site.css", "lib.h",
    "Program.cs", "x/y.hpp", "boot.asm", "start.S"].map((path) => [path, fileKind(path)?.label]));
  assert.deepEqual(labels, {
    "src/main.rs": "RS", "app.py": "PY", "a.tsx": "TS", "b.mjs": "JS", "index.HTM": "HTML", "site.css": "CSS",
    "lib.h": "C", "Program.cs": "C#", "x/y.hpp": "C++", "boot.asm": "ASM", "start.S": "ASM",
  });
});

test("the line under the name says the language in full", () => {
  assert.equal(fileKind("boot.asm").name, "Assembly");
  assert.equal(fileKind("a.cs").name, "C#");
});

test("other files, files without an extension and dotfiles keep the plain icon", () => {
  for (const path of ["notes.txt", "Makefile", ".py", "dir.rs/readme", ""]) assert.equal(fileKind(path), null, path);
});
