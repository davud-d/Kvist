// Formulas in the agent's words. web/markdown.js leaves them as TeX text (class "raw") until a renderer is set; this
// sets KaTeX, the web workspace's copy, and typesets what is already on the page. KaTeX is loaded only once an answer
// holds a formula: most never do, and on a phone its 270 KB of script are not free.

import { setMathRenderer } from "./web/markdown.js";

const BASE = "/workspace/vendor/katex/";
const RAW = ".math.raw, .math-block.raw";
let loading = null;

function load() {
  loading ??= new Promise((resolve, reject) => {
    const css = Object.assign(document.createElement("link"), { rel: "stylesheet", href: `${BASE}katex.min.css` });
    const script = Object.assign(document.createElement("script"), { src: `${BASE}katex.min.js` });
    script.onload = () => resolve(globalThis.katex);
    script.onerror = () => reject(new Error("KaTeX did not load; formulas stay as TeX text"));
    document.head.append(css, script);
  });
  return loading;
}

const render = (katex, tex, display) =>
  katex.renderToString(tex, { displayMode: display, throwOnError: false, output: "html", trust: false });

/** Typesets the raw formulas under `root`, loading KaTeX the first time there are any. */
export async function typeset(root) {
  if (!root.querySelector(RAW)) return;
  let katex;
  try {
    katex = await load();
  } catch (error) {
    // The next answer with a formula tries again (the network may be back by then).
    loading = null;
    console.warn(error.message);
    return;
  }
  setMathRenderer((tex, display) => render(katex, tex, display));
  for (const el of root.querySelectorAll(RAW)) {
    el.insertAdjacentHTML("afterend", render(katex, el.textContent, el.classList.contains("math-block")));
    el.remove();
  }
}
