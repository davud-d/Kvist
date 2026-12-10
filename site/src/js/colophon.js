/**
 * colophon.js — the colophon's live line: how many files this page has loaded
 * and from where, read from the browser's own record of its requests. If
 * anything ever came from another address, the line would say so rather than
 * claim otherwise.
 */

function entries() {
  return [
    ...performance.getEntriesByType("navigation"),
    ...performance.getEntriesByType("resource"),
  ];
}

/** Bytes over the wire when the browser knows them; the body size when it came from a cache. */
const bytes = (entry) => entry.transferSize || entry.encodedBodySize || 0;

function describe(template) {
  const all = entries();
  const foreign = [...new Set(all.map((entry) => new URL(entry.name).host).filter((host) => host !== location.host))];
  const kb = all.reduce((sum, entry) => sum + bytes(entry), 0) / 1024;
  const line = template
    .replace("{files}", String(all.length))
    .replace("{kb}", kb.toFixed(kb < 10 ? 1 : 0))
    .replace("{host}", location.host);
  return foreign.length ? `${line} + ${foreign.join(", ")}` : line;
}

export function mountColophon(node) {
  if (!node || !("performance" in window) || !performance.getEntriesByType) return;
  const template = node.dataset.template;
  const update = () => {
    node.textContent = describe(template);
  };
  update();
  if ("PerformanceObserver" in window) {
    new PerformanceObserver(update).observe({ type: "resource", buffered: false });
  }
}
