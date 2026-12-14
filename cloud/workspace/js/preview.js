// Shared by both cloud chats. The Markdown renderer only supplies escaped, highlighted code.
import { h, icon } from "./dom.js";

const STATIC = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'"><meta name="referrer" content="no-referrer">`;
const labels = {
  en: ["Preview", "Code", "Download code", "Copy", "Copied", "Wrap lines", "Run JavaScript", "Stop", "Share code"],
  ru: ["Просмотр", "Код", "Скачать код", "Копировать", "Скопировано", "Перенос строк", "Запустить JavaScript", "Остановить", "Поделиться кодом"],
};

function download(source) {
  const url = URL.createObjectURL(new Blob([source], { type: "text/html;charset=utf-8" }));
  const link = h("a", { href: url, download: "preview.html" });
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function frameFor(title, source, run) {
  const frame = h("iframe", {
    title, sandbox: run ? "allow-scripts" : "", referrerpolicy: "no-referrer",
    allow: "camera 'none'; microphone 'none'; geolocation 'none'; payment 'none'; clipboard-read 'none'; clipboard-write 'none'",
  });
  if (!run) {
    frame.loading = "lazy";
    frame.srcdoc = STATIC + source;
    return frame;
  }
  // srcdoc inherits the chat's ban on inline JS. Only this separate, sandboxed response allows it.
  frame.src = "/html-preview";
  frame.addEventListener("load", () => frame.contentWindow?.postMessage(source, "*"), { once: true });
  return frame;
}

function cardFor(block, { copy = (text) => navigator.clipboard.writeText(text), share }) {
  const [preview, code, save, copyText, copied, wrap, run, stop, send] = labels[document.documentElement.lang] ?? labels.en;
  const head = h("div", { class: "html-tools" });
  let pre, source, frame;
  let reading = false;
  let running = false;
  let wrapped = false;

  function button(title, glyph, action) {
    const btn = h("button", { type: "button", title, "aria-label": title, onclick: action }, glyph);
    head.append(btn);
    return btn;
  }

  function show(asCode, execute = false) {
    reading = asCode;
    running = execute;
    frame?.remove();
    pre.hidden = !reading;
    if (!reading) {
      frame = frameFor(preview, source, running);
      block.append(frame);
    }
    for (const btn of [wrapButton, copyButton, viewButton]) btn.hidden = !reading;
    codeButton.hidden = reading;
    start.hidden = running || block.dataset.closed !== "true" || !/<script\b|\bon\w+\s*=/i.test(source);
    halt.hidden = !running;
  }

  head.append(h("strong", {}, "‹/› HTML"));
  const wrapButton = button(wrap, icon("wrap", 17), () => {
    wrapped = !wrapped;
    pre.classList.toggle("wrapped", wrapped);
    wrapButton.setAttribute("aria-pressed", String(wrapped));
  });
  const copyButton = button(copyText, icon("copy", 17), async () => {
    try {
      await copy(source);
    } catch (error) {
      if (error.name !== "NotAllowedError" && navigator.clipboard) throw error;
      window.getSelection().selectAllChildren(pre);
      return;
    }
    copyButton.textContent = "✓";
    copyButton.title = copied;
    setTimeout(() => {
      copyButton.replaceChildren(icon("copy", 17));
      copyButton.title = copyText;
    }, 1400);
  });
  button(share ? send : save, icon(share ? "share" : "download", 17), () => share ? share(source) : download(source));
  const start = button(run, [icon("play", 15), "JS"], () => show(false, true));
  const halt = button(stop, "■", () => show(false));
  const codeButton = button(code, icon("code", 18), () => show(true));
  const viewButton = button(preview, icon("play", 17), () => show(false));

  block.updatePreview = (next) => {
    const fresh = next.querySelector("pre");
    const text = fresh.textContent;
    if (pre && text === source && block.dataset.closed === next.dataset.closed) return;
    source = text;
    block.dataset.closed = next.dataset.closed;
    pre = fresh;
    pre.classList.toggle("wrapped", wrapped);
    block.replaceChildren(head, pre);
    show(reading);
  };
  block.updatePreview(block);
  return block;
}

// Keep finished frames mounted as the surrounding prose streams, including their JS state.
export function paintAnswer(el, body, actions = {}) {
  const previous = el.firstElementChild;
  const cards = body.querySelectorAll(":scope > .html-preview");
  if (!cards.length) {
    el.replaceChildren(body);
    return;
  }
  const old = previous?.querySelectorAll(":scope > .html-preview");
  if (!old?.length) {
    cards.forEach((block) => cardFor(block, actions));
    el.replaceChildren(body);
    return;
  }
  for (const node of [...previous.childNodes]) {
    if (!node.updatePreview) node.remove();
  }
  let index = 0;
  for (const node of [...body.childNodes]) {
    if (!node.classList?.contains("html-preview")) {
      previous.insertBefore(node, old[index] ?? null);
      continue;
    }
    if (old[index]) old[index].updatePreview(node);
    else previous.append(cardFor(node, actions));
    index++;
  }
  for (; index < old.length; index++) old[index].remove();
  while (el.lastChild !== previous) el.lastChild.remove();
}
