import assert from "node:assert/strict";
import { test } from "node:test";

import { LIMITS, MiB, planUpload, readable, refusal, uploadAll } from "../js/upload.js";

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
  assert.deepEqual(fine, { paths: ["Incoming/a.txt", "Incoming/b.txt"], skipped: ["bad.txt"], stopped: "" });
  assert.deepEqual(steps, ["1/3", "2/3", "3/3"]);
  const stopped = await uploadAll("default", [entry("a.txt"), entry("limit.txt"), entry("never.txt")], { send });
  assert.deepEqual(stopped, { paths: ["Incoming/a.txt"], skipped: [], stopped: "upload hour limit" });
  assert.equal(sent.at(-1), "default:a.txt");
});
