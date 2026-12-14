// Android can resize the layout for the keyboard. On iOS the visible area can also pan.
// Follow that area without asking the browser to scroll the page back during the animation.
import { closePopover } from "./popover.js";

export function watchViewport() {
  const root = document.documentElement;
  const viewport = window.visualViewport;
  if (!viewport) return;
  let tallest = 0;
  let width = 0;
  let keyboard = false;
  let frame = 0;
  const apply = () => {
    frame = 0;
    if (viewport.scale !== 1) return;
    if (viewport.width !== width) [width, tallest] = [viewport.width, 0];
    tallest = Math.max(tallest, viewport.height);
    root.style.setProperty("--app-h", `${Math.round(viewport.height)}px`);
    root.style.setProperty("--app-top", `${Math.round(viewport.offsetTop)}px`);
    const keyboardNow = viewport.height < tallest - 150;
    if (keyboard && !keyboardNow) closePopover();
    keyboard = keyboardNow;
    root.classList.toggle("keyboard", keyboard);
  };
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(apply);
  };
  viewport.addEventListener("resize", schedule);
  viewport.addEventListener("scroll", schedule);
  apply();
}
