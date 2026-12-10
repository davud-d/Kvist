// Wide tables in the agent's words (web/markdown.js) scroll sideways under the thumb. This marks which edges hide
// more columns (the CSS shades them), pins the first column while it is narrow enough to leave room for the rest, and
// keeps a table where the person scrolled it while the answer around it is still being written: a streaming reply is
// redrawn whole every few dozen milliseconds, and its tables would jump back to the left each time.

const SCROLLER = ".md-table-scroll";
// A pinned first column wider than this share of the table's frame would leave too little room to scroll the rest.
const PIN_SHARE = 0.42;

function mark(scroller) {
  const frame = scroller.parentElement;
  const room = scroller.scrollWidth - scroller.clientWidth;
  frame.classList.toggle("wide", room > 1);
  frame.classList.toggle("more-left", scroller.scrollLeft > 1);
  frame.classList.toggle("more-right", scroller.scrollLeft < room - 1);
}

function pin(scroller) {
  const first = scroller.querySelector("th, td");
  const pinned = Boolean(first) && scroller.parentElement.classList.contains("wide")
    && first.offsetWidth <= scroller.clientWidth * PIN_SHARE;
  scroller.parentElement.classList.toggle("pinned", pinned);
  // Columns settle just right of the pinned one, not under it.
  scroller.style.scrollPaddingLeft = pinned ? `${first.offsetWidth}px` : "";
}

/** Where each table under `root` is scrolled, by the feed item that holds it, to put back after a redraw. */
export function rememberTables(root) {
  const saved = new Map();
  for (const scroller of root.querySelectorAll(SCROLLER)) {
    if (!scroller.scrollLeft) continue;
    const item = scroller.closest(".item");
    const offsets = saved.get(item) ?? new Map();
    offsets.set([...item.querySelectorAll(SCROLLER)].indexOf(scroller), scroller.scrollLeft);
    saved.set(item, offsets);
  }
  return saved;
}

/** Puts the remembered scroll back and marks every table's edges. */
export function fitTables(root, saved = new Map()) {
  for (const [item, offsets] of saved) {
    const scrollers = item.querySelectorAll(SCROLLER);
    for (const [index, left] of offsets) if (scrollers[index]) scrollers[index].scrollLeft = left;
  }
  for (const scroller of root.querySelectorAll(SCROLLER)) {
    mark(scroller);
    pin(scroller);
  }
}

/** Keeps the edge marks in step while a table is scrolled (scroll does not bubble, so it is caught on the way down). */
export function watchTables(root) {
  root.addEventListener("scroll", (event) => {
    if (event.target instanceof Element && event.target.matches(SCROLLER)) mark(event.target);
  }, { capture: true, passive: true });
  window.addEventListener("resize", () => fitTables(root), { passive: true });
}
