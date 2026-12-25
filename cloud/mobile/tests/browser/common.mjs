// What both browser suites use (run.mjs, impatient.mjs).
import { createServer } from "node:net";

/** A port nobody holds right now, as the system gives it. */
export const freePort = () => new Promise((resolve, reject) => {
  const probe = createServer().once("error", reject).listen(0, "127.0.0.1", () => {
    const { port } = probe.address();
    probe.close(() => resolve(port));
  });
});

/**
 * A fresh sheet swallows presses for 300 ms, so that a double tap does not press what came up under the finger (js/sheet.js).
 * No person is that quick on purpose, but this script on a slow machine is: every new sheet is given the time first.
 */
export const patient = (page) => page.addLocatorHandler(page.locator(".sheet:not(.leaving):not([data-seen])").first(), async (sheet) => {
  await sheet.evaluate((node) => new Promise((resolve) => setTimeout(() => { node.dataset.seen = ""; resolve(); }, 350)));
}, { noWaitAfter: true });
