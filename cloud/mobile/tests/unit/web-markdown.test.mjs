import assert from "node:assert/strict";
import { test } from "node:test";
import { renderMarkdown } from "../../js/web/markdown.js";

test("a table keeps its alignment, inline marks and pipes inside code", () => {
  const html = renderMarkdown("| Name | Price |\n|:--|--:|\n| **a** | 10 |\n| `x\\|y` | 2<br>3 |");
  assert.match(html, /^<div class="md-table"><div class="md-table-scroll"><table><thead><tr><th>Name<\/th><th class="md-al-r">Price<\/th>/);
  assert.match(html, /<td><strong>a<\/strong><\/td><td class="md-al-r">10<\/td>/);
  assert.match(html, /<code class="md-code">x\|y<\/code>/);
  assert.match(html, /2<br>3/);
});

test("a header row without its delimiter yet stays a paragraph (as it streams)", () => {
  assert.equal(renderMarkdown("| a | b |"), "<p>| a | b |</p>");
});

test("lists nest by two spaces under a number, keep their start and draw task boxes", () => {
  const html = renderMarkdown("3. one\n4. two\n  - [x] done\n  - [ ] todo\n5. three");
  assert.match(html, /^<ol class="md-list" start="3"><li>one<\/li><li>two<ul class="md-list">/);
  assert.match(html, /<li class="md-task"><span class="md-check on" aria-hidden="true"><\/span>done<\/li>/);
  assert.match(html, /<li class="md-task"><span class="md-check" aria-hidden="true"><\/span>todo<\/li>/);
  assert.match(html, /<li>three<\/li><\/ol>$/);
});

test("a blank line between items makes paragraphs; one inside an item's code does not", () => {
  assert.equal(renderMarkdown("- a\n\n- b"), '<ul class="md-list"><li><p>a</p></li><li><p>b</p></li></ul>');
  const code = renderMarkdown("- a\n  ```\n  x\n\n  y\n  ```\n- b");
  assert.match(code, /^<ul class="md-list"><li>a<pre/);
  assert.match(code, /<code>x\n\ny<\/code>/);
});

test("headings to six levels, setext headings, rules and emphasis", () => {
  assert.equal(renderMarkdown("###### six"), '<h6 class="md-h md-h6">six</h6>');
  assert.equal(renderMarkdown("Title\n==="), '<h1 class="md-h md-h1">Title</h1>');
  assert.equal(renderMarkdown("***"), '<hr class="md-hr">');
  assert.equal(renderMarkdown("**b** *i* ~~s~~ ***bi***"),
    "<p><strong>b</strong> <em>i</em> <del>s</del> <strong><em>bi</em></strong></p>");
  assert.equal(renderMarkdown("snake_case_name and 2 * 3 * 4"), "<p>snake_case_name and 2 * 3 * 4</p>");
});

test("quotes hold blocks and GitHub alerts get their kind", () => {
  assert.equal(renderMarkdown("> a\nlazy\n> > b"), "<blockquote><p>a<br>lazy</p><blockquote><p>b</p></blockquote></blockquote>");
  assert.match(renderMarkdown("> [!WARNING]\n> careful"), /^<blockquote class="md-alert md-alert-warning"><p class="md-alert-title">Warning<\/p><p>careful<\/p>/);
});

test("code blocks get a copy button only when the page asks for one", () => {
  assert.equal(renderMarkdown("```\nx\n```"), '<pre class="md-pre"><code>x</code></pre>');
  const html = renderMarkdown("~~~sh\necho <hi>\n~~~", { copyLabel: "Copy" });
  assert.match(html, /^<div class="md-code-block"><div class="md-code-head"><span>sh<\/span><button type="button" class="md-copy" data-copy>Copy<\/button>/);
  assert.match(html, /&lt;hi&gt;/);
});

test("a picture is a link to it, never loaded; bare and angle links are links", () => {
  const html = renderMarkdown("![cat](https://e.x/c.png) <https://a.b> see https://e.x/a_b.");
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /<a href="https:\/\/e.x\/c.png" class="md-image" data-external>cat<\/a>/);
  assert.match(html, /<a href="https:\/\/a.b" data-external>https:\/\/a.b<\/a>/);
  assert.match(html, /<a href="https:\/\/e.x\/a_b" data-external>https:\/\/e.x\/a_b<\/a>\.<\/p>$/);
});

test("raw HTML stays text and escapes keep their characters", () => {
  assert.equal(renderMarkdown("<b onclick=x>hi</b> \\*no\\*"), "<p>&lt;b onclick=x&gt;hi&lt;/b&gt; *no*</p>");
});

test("a half-typed answer never throws and never leaks a placeholder", () => {
  const text = "# T\n\n| a | b |\n|---|---|\n| `c` | **d** |\n\n1. x\n   - [x] y\n\n> [!NOTE]\n> z\n\n```js\nlet a = 1;\n```\n[l](https://e.x)";
  for (let i = 0; i <= text.length; i++) {
    const html = renderMarkdown(text.slice(0, i), { copyLabel: "Copy" });
    assert.doesNotMatch(html, /[\u0000-\u0002]|undefined/);
  }
});

test("deep nesting is bounded", () => {
  assert.doesNotThrow(() => renderMarkdown(">".repeat(5000) + " x"));
  assert.doesNotThrow(() => renderMarkdown(Array.from({ length: 3000 }, (_, i) => `${" ".repeat(i * 2)}- x`).join("\n")));
});

test("only opted-in HTML fences get preview controls and the source stays escaped", () => {
  const source = '~~~HTML\n<script>alert(1)</script><img src=x onerror="bad()">';
  const options = { preview: true, copyLabel: "Copy" };
  assert.doesNotMatch(renderMarkdown(source), /html-preview/);
  assert.doesNotMatch(renderMarkdown(source.replace("HTML", "js"), options), /html-preview/);
  const live = renderMarkdown(source, options);
  assert.match(live, /class="html-preview" data-closed="false"/);
  assert.doesNotMatch(live, /<(script|img|iframe)\b/);
  assert.match(renderMarkdown(source + "\n~~~", options), /data-closed="true"/);
});
