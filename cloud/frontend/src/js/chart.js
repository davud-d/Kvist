// The hours of the period as a picture: the balance as a step line from the ledger, today, and the
// period's pace carried forward to where the hours would run out. Built as SVG nodes, never markup.
import { h } from "./dom.js";
import { shortDate } from "./format.js";

const SVG = "http://www.w3.org/2000/svg";
const W = 600;
const H = 132;

function svg(tag, attrs) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

/**
 * `points` from balanceSeries; `forecast` from runoutForecast (or null); `total` the period's hours in
 * seconds. Returns a figure whose words (axis, label) are text, so they keep the page's type.
 */
export function balanceChart({ points, forecast, total, periodStart, periodEnd, nowMs = Date.now(), lang, label }) {
  const start = Date.parse(periodStart);
  const end = Date.parse(periodEnd);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || points.length < 2) return null;
  const top = Math.max(total, ...points.map((point) => point.seconds), 1);
  const x = (at) => ((Math.min(Math.max(at, start), end) - start) / (end - start)) * W;
  const y = (seconds) => H - (Math.max(0, seconds) / top) * (H - 6);
  const line = points.map((point, index) => `${index ? "L" : "M"}${x(point.at).toFixed(1)},${y(point.seconds).toFixed(1)}`).join("");
  const last = points.at(-1);
  const area = `${line}L${x(last.at).toFixed(1)},${H}L${x(points[0].at).toFixed(1)},${H}Z`;

  const picture = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", "aria-hidden": "true" });
  for (const share of [0.5, 1]) {
    picture.append(svg("line", { class: "grid-line", x1: 0, x2: W, y1: y(top * share), y2: y(top * share), "vector-effect": "non-scaling-stroke" }));
  }
  picture.append(svg("path", { class: "area", d: area }));
  picture.append(svg("line", { class: "base-line", x1: 0, x2: W, y1: H, y2: H, "vector-effect": "non-scaling-stroke" }));
  picture.append(svg("path", { class: "balance", d: line, "vector-effect": "non-scaling-stroke" }));

  // Markers are HTML over the picture: the picture stretches to its width, a square must not.
  const marker = (kind, at, seconds) =>
    h(`span.chart-mark.${kind}`, { style: `left:${((x(at) / W) * 100).toFixed(2)}%;top:${y(seconds).toFixed(1)}px` });
  const marks = [];

  // The pace of the period, carried forward from now: to the runout, or to the next charge.
  if (forecast && forecast.tone !== "empty" && last.seconds > 0) {
    const used = forecast.used;
    const elapsed = nowMs - start;
    const rate = elapsed > 0 ? used / elapsed : 0;
    const stopAt = Math.min(end, rate > 0 ? nowMs + last.seconds / rate : end);
    const stopSeconds = Math.max(0, last.seconds - rate * (stopAt - nowMs));
    const short = stopAt < end;
    picture.append(svg("path", {
      class: `pace${short ? " short" : ""}`,
      d: `M${x(nowMs).toFixed(1)},${y(last.seconds).toFixed(1)}L${x(stopAt).toFixed(1)},${y(stopSeconds).toFixed(1)}`,
      "vector-effect": "non-scaling-stroke",
    }));
    if (short) marks.push(marker("runout", stopAt, 0));
  }
  picture.append(svg("line", { class: "now-line", x1: x(nowMs), x2: x(nowMs), y1: 0, y2: H, "vector-effect": "non-scaling-stroke" }));
  marks.push(marker("now", nowMs, last.seconds));

  return h("figure.chart", { role: "img", "aria-label": label },
    picture,
    marks,
    h("figcaption.chart-axis", { "aria-hidden": "true" },
      h("span", {}, shortDate(new Date(start).toISOString(), lang)),
      h("span", {}, shortDate(new Date(end).toISOString(), lang))));
}
