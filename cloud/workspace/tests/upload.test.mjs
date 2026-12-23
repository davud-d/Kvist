import assert from "node:assert/strict";
import { test } from "node:test";

import { CANCELLED, entriesFromDrop, LIMITS, mayGo, MiB, newEntries, planUpload, readable, refusal, refusedLine, SIGNED_OUT, uploadAll, uploadOne } from "../js/upload.js";

const entry = (path, size = 100) => ({ path, file: { name: path.split("/").at(-1), size } });

test("only what Kvist reads goes; the rest of a folder is left out and counted", () => {
  assert.equal(readable("a.XLSX"), true);
  assert.equal(readable(".DS_Store"), false);
  assert.equal(readable("run.exe"), false);
  const plan = planUpload([entry("Отчёты/a.xlsx"), entry("Отчёты/.DS_Store"), entry("Отчёты/b.pdf", 21 * MiB), entry("c.docx")]);
  assert.deepEqual(plan.ok.map((item) => item.path), ["Отчёты/a.xlsx", "c.docx"]);
  assert.equal(plan.wrongType, 1);
  assert.equal(plan.tooBig, 1);
});

test("a message names at most fifty files, counting those already waiting", () => {
  const many = Array.from({ length: 60 }, (_, i) => entry(`f${i}.csv`));
  const plan = planUpload(many, 10);
  assert.equal(plan.ok.length, LIMITS.perMessage - 10);
  assert.equal(plan.tooMany, true);
  assert.equal(planUpload(many.slice(0, 5)).tooMany, false);
});

test("the server's refusals are said in the person's words", () => {
  assert.equal(refusal(413, ""), "upload too big");
  assert.equal(refusal(429, ""), "upload hour limit");
  assert.equal(refusal(415, ""), "upload wrong type");
  assert.equal(refusal(409, "runner_update_needed"), "upload runner update");
  assert.equal(refusal(500, ""), "upload failed");
});

test("files go one by one; a wrong type is skipped, a limit stops everything", async () => {
  const sent = [];
  const send = async (project, item) => {
    if (item.path === "bad.txt") throw { key: "upload wrong type" };
    if (item.path === "limit.txt") throw { key: "upload hour limit" };
    sent.push(`${project}:${item.path}`);
    return `Incoming/${item.path}`;
  };
  const steps = [];
  const onStep = (done, total) => steps.push(`${done}/${total}`);
  const fine = await uploadAll("7", [entry("a.txt"), entry("bad.txt"), entry("b.txt")], { send, onStep });
  assert.deepEqual(fine, { paths: ["Incoming/a.txt", "Incoming/b.txt"], skipped: ["bad.txt"], refused: [{ path: "bad.txt", key: "upload wrong type" }], stopped: "" });
  assert.deepEqual(steps, ["1/3", "2/3", "3/3"]);
  const stopped = await uploadAll("default", [entry("a.txt"), entry("limit.txt"), entry("never.txt")], { send });
  assert.deepEqual(stopped, { paths: ["Incoming/a.txt"], skipped: [], refused: [], stopped: "upload hour limit" });
  assert.equal(sent.at(-1), "default:a.txt");
});

test("one bad file does not stop the folder: the others go on and the refused ones are listed at the end", async () => {
  const send = async (_project, item) => {
    if (item.path === "deep/bad.txt") throw { status: 400, code: "bad_path", key: "upload failed" };
    if (item.path === "clash.txt") throw { status: 409, code: "conflict", key: "upload failed" };
    return `Incoming/${item.path}`;
  };
  const result = await uploadAll("7", [entry("a.txt"), entry("deep/bad.txt"), entry("clash.txt"), entry("b.txt")], { send });
  assert.deepEqual(result.paths, ["Incoming/a.txt", "Incoming/b.txt"]);
  assert.deepEqual(result.refused.map((one) => one.path), ["deep/bad.txt", "clash.txt"]);
  assert.equal(result.stopped, "");
  const down = async () => { throw { status: 0, code: "network", key: "upload failed" }; };
  assert.equal((await uploadAll("7", [entry("a.txt"), entry("b.txt")], { send: down })).stopped, "upload failed", "no connection stops the run");
  const waking = async () => { throw { status: 409, code: "machine_waking", key: "upload failed" }; };
  assert.equal((await uploadAll("7", [entry("a.txt"), entry("b.txt")], { send: waking })).paths.length, 0);
});

test("the closing line names the refused files, with the reason when it is one", () => {
  const say = (key) => ({ "upload refused": "Not uploaded: {files}.", "upload and more": "and {n} more", "upload wrong type": "Wrong type." })[key] ?? key;
  const one = (path) => ({ path, key: "upload wrong type" });
  assert.equal(refusedLine([one("a/x.exe"), one("y.bin")], say), "Not uploaded: x.exe, y.bin. Wrong type.");
  assert.equal(refusedLine([one("1"), one("2"), one("3"), one("4"), one("5")], say), "Not uploaded: 1, 2, 3 and 2 more. Wrong type.");
});

test("the folder chip is not squeezed into a fixed square: its name and count must fit", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../css/chat.css", import.meta.url), "utf8");
  const rule = css.split("\n").find((line) => line.startsWith(".attach-tray .thumb.doc {"));
  assert.match(rule, /height: auto/);
});

test("what the machine, the name or the session refuses is not blamed on the person's connection", async () => {
  const { lang, t } = await import("../js/i18n.js");
  const before = lang.current;
  const keys = [[409, "machine_waking"], [409, "no_machine"], [400, "bad_path"], [507, "disk_full"], [402, "no_hours"], [409, "machine_suspended"], [401, "not_signed_in"]].map(([status, code]) => refusal(status, code));
  assert.deepEqual(keys, ["upload machine waking", "upload machine waking", "upload bad name", "upload disk full", "upload no time", "upload machine suspended", "upload signed out"]);
  try {
    for (lang.current of ["en", "ru"]) for (const key of keys) assert.notEqual(t(key), key, `${lang.current}: ${key}`);
  } finally {
    lang.current = before;
  }
});

test("signed out in the middle stops the run instead of dropping every file one by one", async () => {
  const send = async () => { throw { status: 401, code: "not_signed_in", key: refusal(401, "not_signed_in") }; };
  const result = await uploadAll("7", [entry("a.txt"), entry("b.txt")], { send });
  assert.equal(result.stopped, SIGNED_OUT);
  assert.deepEqual(result.refused, []);
});

test("cancel stops the file on its way and every one after it", async () => {
  const stop = new AbortController();
  let made = 0;
  const request = () => {
    made += 1;
    const xhr = { upload: {}, open() {}, setRequestHeader() {}, send() { queueMicrotask(() => stop.abort()); }, abort() { xhr.onabort(); } };
    return xhr;
  };
  const send = (project, item) => uploadOne(project, { ...item, file: new File(["x"], "a.txt") }, { signal: stop.signal, request });
  const result = await uploadAll("7", [entry("a.txt"), entry("b.txt")], { send });
  assert.equal(result.stopped, CANCELLED);
  assert.equal(made, 1);
});

test("a message waits for the file picked for it; only a folder may leave some behind", () => {
  const no = (path) => ({ path, key: "upload wrong type" });
  assert.equal(mayGo({ paths: ["Incoming/a.pdf"], refused: [], stopped: "" }), true);
  assert.equal(mayGo({ paths: [], refused: [no("contract.pdf")], stopped: "" }), false);
  assert.equal(mayGo({ paths: ["Incoming/a.pdf"], refused: [no("b.pdf")], stopped: "" }), false);
  assert.equal(mayGo({ paths: ["Incoming/d/a.pdf"], refused: [no("d/b.pdf")], stopped: "" }), true);
  assert.equal(mayGo({ paths: [], refused: [no("d/b.pdf")], stopped: "" }), false);
  assert.equal(mayGo({ paths: ["Incoming/a.pdf"], refused: [], stopped: "upload hour limit" }), false);
});

test("a file chosen twice goes once; a changed one is another file", () => {
  const file = (path, size, lastModified) => ({ path, file: { name: path, size, lastModified } });
  const held = [file("a.xlsx", 5, 1)];
  assert.deepEqual(newEntries([file("a.xlsx", 5, 1), file("a.xlsx", 5, 2), file("b.xlsx", 5, 1)], held).map((one) => [one.path, one.file.lastModified]), [["a.xlsx", 2], ["b.xlsx", 1]]);
});

test("a file's name is said as it is, also with the signs replace() reads", () => {
  assert.equal(refusedLine([{ path: "cost$&.csv", key: "k" }], (key) => (key === "upload refused" ? "No: {files}." : "")), "No: cost$&.csv. ");
});

test("no time left, a stopped machine and a full disk stop the run: every other file would be refused the same way", async () => {
  for (const [status, code] of [[402, "no_hours"], [409, "machine_suspended"], [507, "disk_full"]]) {
    let asked = 0;
    const send = async () => { asked += 1; throw { status, code, key: refusal(status, code) }; };
    const result = await uploadAll("7", [entry("a.txt"), entry("b.txt")], { send });
    assert.deepEqual([asked, result.stopped, result.refused], [1, refusal(status, code), []], code);
  }
});

test("a file the computer will not open is that file's own trouble; a dead link stops everything", async () => {
  const request = () => {
    const xhr = { upload: {}, open() {}, setRequestHeader() {}, send() { queueMicrotask(() => xhr.onerror()); } };
    return xhr;
  };
  const closed = Object.assign(new File(["x"], "closed.txt"), { slice: () => ({ arrayBuffer: () => Promise.reject(new DOMException("no", "NotReadableError")) }) });
  const send = (project, item) => (item.path === "d/fine.txt" ? Promise.resolve("Incoming/d/fine.txt") : uploadOne(project, item, { request }));
  const folder = await uploadAll("7", [{ path: "d/closed.txt", file: closed }, { path: "d/fine.txt", file: new File(["x"], "fine.txt") }], { send });
  assert.deepEqual([folder.paths, folder.refused, folder.stopped], [["Incoming/d/fine.txt"], [{ path: "d/closed.txt", key: "upload unreadable" }], ""]);
  const dead = await uploadAll("7", [{ path: "a.txt", file: new File(["x"], "a.txt") }, entry("b.txt")], { send });
  assert.equal(dead.stopped, "upload failed");
});

test("a dropped folder with a closed subfolder gives the rest and counts what did not open", async () => {
  const leaf = (name) => ({ isFile: true, name, file: (ok) => ok(new File(["x"], name)) });
  const dir = (name, children) => ({ isFile: false, name, createReader: () => {
    const left = [children, []];
    return { readEntries: (ok, no) => (children ? ok(left.shift()) : no(new DOMException("no", "NotReadableError"))) };
  } });
  const item = (entry) => ({ kind: "file", webkitGetAsEntry: () => entry });
  const { entries, closed } = await entriesFromDrop({ items: [item(dir("Отчёты", [leaf("a.csv"), dir("closed", null), leaf("b.csv")]))] });
  assert.deepEqual(entries.map((one) => one.path), ["Отчёты/a.csv", "Отчёты/b.csv"]);
  assert.equal(closed, 1);
});

test("what the server could not do itself is not blamed on the person's connection", () => {
  assert.equal(refusal(502, "upload_failed"), "upload not taken");
  assert.equal(refusal(504, "upload_timeout"), "upload not taken");
});
