// Shared by independently packaged clients. Run scripts/sync_mentions.py after editing.
export function mountMentions(input, choices) {
  const menu = document.createElement("div");
  menu.setAttribute("role", "listbox");
  Object.assign(menu.style, {
    position: "fixed", zIndex: "10000", overflow: "auto", maxHeight: "32vh",
    background: "Canvas", color: "CanvasText", colorScheme: "light dark",
    border: "1px solid GrayText", borderRadius: "10px", padding: "4px",
    boxShadow: "0 4px 18px #0003", font: "14px/1.5 monospace",
  });
  let index = 0;
  let version = 0;
  function close() {
    version++;
    menu.remove();
  }
  function highlight() {
    Array.from(menu.children).forEach((row, i) => {
      row.setAttribute("aria-selected", String(i === index));
      row.style.background = i === index ? "Highlight" : "transparent";
      row.style.color = i === index ? "HighlightText" : "inherit";
    });
    menu.children[index]?.scrollIntoView({ block: "nearest" });
  }
  function choose(item) {
    close();
    input.value = item + " ";
    input.focus();
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }
  async function update() {
    close();
    if (!/^@\S*$/.test(input.value)) return;
    const request = version;
    const query = input.value.toLowerCase();
    const items = await choices();
    if (request !== version || !input.isConnected) return;
    menu.replaceChildren();
    for (const item of items ?? []) {
      if (typeof item !== "string" || !item.toLowerCase().startsWith(query)) continue;
      const row = document.createElement("div");
      row.setAttribute("role", "option");
      row.textContent = item;
      Object.assign(row.style, { cursor: "pointer", padding: "6px 10px", overflowWrap: "anywhere" });
      row.onpointerdown = (event) => event.preventDefault();
      row.onclick = () => choose(item);
      menu.append(row);
    }
    if (!menu.childElementCount) return;
    const rect = input.getBoundingClientRect();
    Object.assign(menu.style, { left: rect.left + "px", bottom: (innerHeight - rect.top + 6) + "px",
      width: Math.min(innerWidth - rect.left - 20, Math.max(280, rect.width)) + "px" });
    document.body.append(menu);
    index = 0;
    highlight();
  }
  input.addEventListener("input", update);
  input.addEventListener("focus", update);
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (event) => {
    if (!menu.isConnected || event.isComposing || event.shiftKey) return;
    const key = event.key;
    if (!["Escape", "Enter", "Tab", "ArrowUp", "ArrowDown"].includes(key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (key === "Escape") return close();
    if (key === "Enter" || key === "Tab") return choose(menu.children[index].textContent);
    const count = menu.childElementCount;
    index = (index + (key === "ArrowUp" ? -1 : 1) + count) % count;
    highlight();
  }, true);
}
