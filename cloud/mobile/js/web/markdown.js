// Vendored from cloud/workspace/js/markdown.js (the web workspace). Keep in step by hand.
// A safe Markdown renderer for what a model writes, close to GitHub's: headings, paragraphs, nested lists with task
// boxes, quotes and GitHub alerts, tables with alignment, fenced code, rules, inline code, bold, italics,
// strikethrough, links and formulas. Everything is escaped first; the only tags in the output are ours.

import { familyOf, highlightLine } from "./highlight.js";

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ESCAPES[c]);
}

/** Only web links; `javascript:` and friends stay text. */
export function safeUrl(url) {
  return /^https?:\/\/[^\s"'<>]+$/i.test(url) && !/[\u0000-\u001f\u007f]/.test(url) ? url : null;
}

// -- inline ---------------------------------------------------------------------------------------------------------

// Finished pieces of HTML (code, links, escapes) are swapped for \u0002<n>\u0002 so the emphasis rules never read
// inside them; the tokens are put back once, at the end of the block that made them.
const TOKEN = /\u0002(\d+)\u0002/g;
const LETTER = "\\p{L}\\p{N}_";
const STRONG_UNDERSCORE = new RegExp(`(^|[^${LETTER}])__(?=\\S)([\\s\\S]*?\\S)__(?![${LETTER}])`, "gu");
const EM_UNDERSCORE = new RegExp(`(^|[^${LETTER}])_(?=\\S)([^_]*?\\S)_(?![${LETTER}])`, "gu");

function keep(tokens, html) {
  tokens.push(html);
  return `\u0002${tokens.length - 1}\u0002`;
}

function anchor(tokens, url, labelHtml, cls = "") {
  return keep(tokens, `<a href="${escapeHtml(url)}"${cls ? ` class="${cls}"` : ""} data-external>${labelHtml}</a>`);
}

function inline(source, tokens) {
  if (!/[`\\<\[*_~:\n]/.test(source)) return escapeHtml(source);
  const text = source
    // A code span ends at a run of backticks as long as the one that opened it; nothing inside it is markup.
    .replace(/(`+)(?!`)([\s\S]*?[^`])\1(?!`)/g, (_, ticks, code) => {
      const body = code.replace(/\n/g, " ").replace(/^ (.*\S.*) $/, "$1");
      return keep(tokens, `<code class="md-code">${escapeHtml(body)}</code>`);
    })
    .replace(/\\([!-/:-@[-`{-~])/g, (_, ch) => keep(tokens, escapeHtml(ch)))
    // Models put <br> in table cells to break a line there: the one tag taken as meant.
    .replace(/<br\s*\/?>/gi, () => keep(tokens, "<br>"))
    .replace(/<(https?:\/\/[^\s<>]+)>/g, (whole, url) => (safeUrl(url) ? anchor(tokens, url, escapeHtml(url)) : whole))
    // A picture is never loaded from the model's address: it is a link to it, named by its alt text.
    .replace(/!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"\n]*")?\s*\)/g, (whole, alt, href) => {
      const url = safeUrl(href);
      return url ? anchor(tokens, url, escapeHtml(alt || url), "md-image") : whole;
    })
    .replace(/\[((?:[^[\]\n]|\[[^\]\n]*\])+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"\n]*")?\s*\)/g, (whole, label, href) => {
      const url = safeUrl(href);
      return url ? anchor(tokens, url, inline(label, tokens)) : whole;
    })
    .replace(/(^|[^\w/"'=@\u0002])(https?:\/\/[^\s<>\u0000-\u001f]*[^\s<>\u0000-\u001f.,;:!?)\]'"*_~])/g,
      (whole, before, url) => (safeUrl(url) ? before + anchor(tokens, url, escapeHtml(url)) : whole));
  return emphasis(escapeHtml(text));
}

function emphasis(html) {
  // Most cells and lines have no marks at all: they skip the seven passes (a long answer repaints as it streams).
  if (!/[*_~\n]/.test(html)) return html;
  return html
    .replace(/\*\*\*(?=\S)([\s\S]*?\S)\*\*\*/g, "<strong><em>$1</em></strong>")
    .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
    .replace(STRONG_UNDERSCORE, "$1<strong>$2</strong>")
    .replace(/(^|[^*\p{L}\p{N}])\*(?=[^\s*])([^*]*?[^\s*])\*(?![*\p{L}\p{N}])/gu, "$1<em>$2</em>")
    .replace(EM_UNDERSCORE, "$1<em>$2</em>")
    .replace(/~~(?=\S)([\s\S]*?\S)~~/g, "<del>$1</del>")
    .replace(/\n/g, "<br>");
}

function restore(html, tokens) {
  let out = html;
  // A link's label can hold code: tokens nest, so put them back until none is left.
  for (let pass = 0; pass < 8 && out.includes("\u0002"); pass++) out = out.replace(TOKEN, (_, i) => tokens[Number(i)] ?? "");
  return out;
}

// -- formulas -------------------------------------------------------------------------------------------------------

let mathRenderer = null;

/** `fn(tex, display) -> html`; without one, formulas stay readable as TeX text. */
export function setMathRenderer(fn) {
  mathRenderer = fn;
}

function renderMath(tex, display) {
  let html = null;
  try {
    html = mathRenderer ? mathRenderer(tex, display) : null;
  } catch {
    html = null;
  }
  const tag = display ? "div" : "span";
  return html ?? `<${tag} class="${display ? "math-block" : "math"} raw">${escapeHtml(tex)}</${tag}>`;
}

const FORMULAS = [
  [/\$\$([\s\S]+?)\$\$/g, true],
  [/\\\[([\s\S]+?)\\\]/g, true],
  [/\\\(([\s\S]+?)\\\)/g, false],
  // `$x$` only when it hugs its content and is not followed by a digit, so prices stay prices.
  [/(?<![\\$\w])\$(?=\S)([^$\n]*?\S)\$(?![\w$])/g, false],
];

/** Swaps formulas for tokens (outside code) so Markdown never reads inside them. */
function takeFormulas(source, found) {
  return source
    .split(/(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)/)
    .map((part, i) => {
      if (i % 2) return part;
      let text = part;
      for (const [pattern, display] of FORMULAS) {
        text = text.replace(pattern, (_, tex) => {
          found.push(renderMath(tex.trim(), display));
          return `\u0001${found.length - 1}\u0001`;
        });
      }
      return text;
    })
    .join("");
}

function putFormulas(html, formulas) {
  return html.replace(/\u0001(\d+)\u0001/g, (_, i) => formulas[Number(i)]);
}

// -- blocks ---------------------------------------------------------------------------------------------------------

const FENCE = /^( {0,3})(`{3,}|~{3,})[ \t]*([^\s`]*)[^`]*$/;
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$/;
const RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const QUOTE = /^ {0,3}> ?(.*)$/;
const ITEM = /^( *)([-*+]|\d{1,9}[.)])(?:[ \t]+(.*)|[ \t]*$)/;
const DELIMITER = /^ *\|? *:?-+:? *(?:\| *:?-+:? *)*\|? *$/;
const ALERT = /^\[!(note|tip|important|warning|caution)\][ \t]*$/i;
// Deeper than this a quote or a list is shown as text: a page of ">>>>" must not exhaust the stack.
const MAX_DEPTH = 16;

const indentOf = (line) => line.match(/^ */)[0].length;
const blank = (line) => !line.trim();

function isTableStart(line, next) {
  return line.includes("|") && next !== undefined && next.includes("|") && DELIMITER.test(next)
    && cells(line).length === cells(next).length;
}

/** Whether `line` begins a block of its own, so a paragraph ends before it. */
function startsBlock(line, next) {
  if (FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line)) return true;
  const item = line.match(ITEM);
  if (item && item[3]?.trim()) return true;
  return isTableStart(line, next);
}

/** A table row's cells: split on pipes outside code spans and not escaped. */
function cells(row) {
  const out = [""];
  let ticks = 0;
  const text = row.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "");
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === "\\" && text[i + 1] === "|") {
      // Inside code the backslash only kept the pipe from splitting the row; outside, inline() takes it off.
      out[out.length - 1] += ticks ? "|" : "\\|";
      i++;
    } else if (ch === "`") {
      let run = 1;
      while (text[i + run] === "`") run++;
      ticks = ticks === run ? 0 : ticks || run;
      out[out.length - 1] += "`".repeat(run);
      i += run - 1;
    } else if (ch === "|" && !ticks) out.push("");
    else out[out.length - 1] += ch;
  }
  return out.map((cell) => cell.trim());
}

function renderTable(lines, start, tokens) {
  const aligns = cells(lines[start + 1]).map((cell) => {
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    return left && right ? "c" : right ? "r" : "";
  });
  const row = (line, tag) => {
    const values = cells(line);
    return `<tr>${aligns.map((align, k) => `<${tag}${align ? ` class="md-al-${align}"` : ""}>${inline(values[k] ?? "", tokens)}</${tag}>`).join("")}</tr>`;
  };
  const body = [];
  let i = start + 2;
  while (i < lines.length && !blank(lines[i]) && !startsBlock(lines[i], lines[i + 1])) body.push(row(lines[i++], "td"));
  // The outer box holds the edge shadows, the inner one scrolls sideways under them.
  const html = `<div class="md-table"><div class="md-table-scroll"><table><thead>${row(lines[start], "th")}</thead>`
    + `${body.length ? `<tbody>${body.join("")}</tbody>` : ""}</table></div></div>`;
  return { html, next: i };
}

function renderCode(body, lang, options) {
  const family = familyOf(lang);
  // highlightLine escapes every character itself and adds only its own spans.
  const code = `<code>${body.map((line) => highlightLine(line, family)).join("\n")}</code>`;
  if (!options.copyLabel) return `<pre class="md-pre"${lang ? ` data-lang="${escapeHtml(lang)}"` : ""}>${code}</pre>`;
  return `<div class="md-code-block"><div class="md-code-head"><span>${escapeHtml(lang)}</span>`
    + `<button type="button" class="md-copy" data-copy>${escapeHtml(options.copyLabel)}</button></div>`
    + `<pre class="md-pre">${code}</pre></div>`;
}

function renderFence(lines, start, match, options) {
  const [, indent, mark, lang] = match;
  const close = new RegExp(`^ {0,3}${mark[0] === "`" ? "`" : "~"}{${mark.length},}[ \\t]*$`);
  const strip = new RegExp(`^ {0,${indent.length}}`);
  const body = [];
  let i = start + 1;
  // While the answer streams the closing line may not have come yet: the code so far is shown as it is.
  while (i < lines.length && !close.test(lines[i])) body.push(lines[i++].replace(strip, ""));
  const html = renderCode(body, lang, options);
  if (options.preview && /^html?$/i.test(lang) && body.length) {
    return { html: `<div class="html-preview" data-closed="${i < lines.length}">${html}</div>`, next: i + 1 };
  }
  return { html, next: i + 1 };
}

function renderQuote(lines, start, tokens, options, depth) {
  const body = [];
  let i = start;
  while (i < lines.length) {
    const quoted = lines[i].match(QUOTE);
    if (quoted) body.push(quoted[1]);
    // A line right after quoted text, without its ">", still belongs to that paragraph (a "lazy" line).
    else if (!blank(lines[i]) && body.length && !blank(body.at(-1)) && !startsBlock(lines[i], lines[i + 1])) body.push(lines[i]);
    else break;
    i++;
  }
  const alert = body[0]?.match(ALERT);
  if (!alert) return { html: `<blockquote>${renderBlocks(body, tokens, options, depth + 1)}</blockquote>`, next: i };
  const kind = alert[1].toLowerCase();
  const title = `<p class="md-alert-title">${kind[0].toUpperCase()}${kind.slice(1)}</p>`;
  return { html: `<blockquote class="md-alert md-alert-${kind}">${title}${renderBlocks(body.slice(1), tokens, options, depth + 1)}</blockquote>`, next: i };
}

/** One list item from `start`: its lines with the item's indent taken off, and where the next line is. */
function readItem(lines, start, base) {
  const [, lead, marker, rest = ""] = lines[start].match(ITEM);
  const gap = lines[start].slice(lead.length + marker.length).match(/^[ \t]*/)[0].length;
  const content = lead.length + marker.length + (gap > 4 || !rest ? 1 : gap);
  const body = [rest];
  let i = start + 1;
  while (i < lines.length) {
    const line = lines[i];
    if (blank(line)) {
      let j = i;
      while (j < lines.length && blank(lines[j])) j++;
      if (j >= lines.length || indentOf(lines[j]) <= base) break;
      while (i < j) body.push(lines[i++].trim());
      continue;
    }
    // Models nest by two spaces under "1." as often as by three: anything indented past the marker is inside.
    if (indentOf(line) > base) body.push(line.slice(Math.min(indentOf(line), content)));
    else if (!blank(body.at(-1)) && !startsBlock(line, lines[i + 1]) && !ITEM.test(line)) body.push(line.trim());
    else break;
    i++;
  }
  return { body, next: i };
}

/** A blank line between two of an item's blocks (not inside its code) spaces the whole list out into paragraphs. */
function hasGap(body) {
  let fence = null;
  for (let k = 0; k < body.length - 1; k++) {
    const open = body[k].match(FENCE);
    if (fence) {
      if (new RegExp(`^ {0,3}${fence[0] === "`" ? "`" : "~"}{${fence.length},}[ \\t]*$`).test(body[k])) fence = null;
    } else if (open) fence = open[2];
    else if (blank(body[k]) && body.slice(k + 1).some((line) => !blank(line))) return true;
  }
  return false;
}

function renderList(lines, start, tokens, options, depth) {
  const first = lines[start].match(ITEM);
  const base = first[1].length;
  const ordered = /\d/.test(first[2]);
  const items = [];
  let loose = false;
  let i = start;
  while (i < lines.length) {
    const item = readItem(lines, i, base);
    if (hasGap(item.body)) loose = true;
    items.push(item.body);
    i = item.next;
    let j = i;
    while (j < lines.length && blank(lines[j])) j++;
    const next = lines[j]?.match(ITEM);
    if (!next || indentOf(lines[j]) > base + 3 || /\d/.test(next[2]) !== ordered) break;
    if (j > i) loose = true;
    i = j;
  }
  const tag = ordered ? "ol" : "ul";
  const number = ordered ? Number.parseInt(first[2], 10) : 1;
  const startAttr = number !== 1 ? ` start="${number}"` : "";
  const html = items.map((body) => {
    const task = body[0].match(/^\[([ xX])\][ \t]+(.*)$/);
    if (!task) return `<li>${renderBlocks(body, tokens, options, depth + 1, !loose)}</li>`;
    const box = `<span class="md-check${task[1] === " " ? "" : " on"}" aria-hidden="true"></span>`;
    return `<li class="md-task">${box}${renderBlocks([task[2], ...body.slice(1)], tokens, options, depth + 1, !loose)}</li>`;
  }).join("");
  return { html: `<${tag} class="md-list"${startAttr}>${html}</${tag}>`, next: i };
}

function renderParagraph(lines, start, tokens, tight) {
  const text = [];
  let i = start;
  while (i < lines.length && !blank(lines[i])) {
    const line = lines[i];
    // "Title" over "===" or "---" is a heading (as on GitHub), not a paragraph and a rule.
    const setext = text.length ? line.match(/^ {0,3}(=+|-{2,})[ \t]*$/) : null;
    if (setext) {
      const level = setext[1][0] === "=" ? 1 : 2;
      return { html: `<h${level} class="md-h md-h${level}">${inline(text.join("\n"), tokens)}</h${level}>`, next: i + 1 };
    }
    if (text.length && startsBlock(line, lines[i + 1])) break;
    text.push(line.trim().replace(/\\$/, ""));
    i++;
  }
  const html = inline(text.join("\n"), tokens);
  return { html: tight ? html : `<p>${html}</p>`, next: i };
}

function renderBlock(lines, i, tokens, options, depth, tight) {
  const line = lines[i];
  const fence = line.match(FENCE);
  if (fence) return renderFence(lines, i, fence, options);
  const heading = line.match(HEADING);
  if (heading) {
    const level = heading[1].length;
    return { html: `<h${level} class="md-h md-h${level}">${inline(heading[2] ?? "", tokens)}</h${level}>`, next: i + 1 };
  }
  if (RULE.test(line)) return { html: '<hr class="md-hr">', next: i + 1 };
  if (depth >= MAX_DEPTH) return renderParagraph(lines, i, tokens, tight);
  if (QUOTE.test(line)) return renderQuote(lines, i, tokens, options, depth);
  if (isTableStart(line, lines[i + 1])) return renderTable(lines, i, tokens);
  if (ITEM.test(line)) return renderList(lines, i, tokens, options, depth);
  return renderParagraph(lines, i, tokens, tight);
}

function renderBlocks(lines, tokens, options, depth = 0, tight = false) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    if (blank(lines[i])) {
      i++;
      continue;
    }
    const block = renderBlock(lines, i, tokens, options, depth, tight);
    out.push(block.html);
    i = block.next;
  }
  return out.join("");
}

/**
 * HTML for a model's Markdown. `copyLabel`, when given, puts a copy button (`data-copy`) over each code block; the
 * page handles its clicks.
 */
export function renderMarkdown(raw, options = {}) {
  const formulas = [];
  const source = takeFormulas(String(raw).replace(/[\u0000-\u0002]/g, ""), formulas);
  const lines = source.replace(/\r\n?/g, "\n").split("\n").map((line) => line.replace(/^\t+/, (tabs) => "    ".repeat(tabs.length)));
  const tokens = [];
  return putFormulas(restore(renderBlocks(lines, tokens, options), tokens), formulas);
}
