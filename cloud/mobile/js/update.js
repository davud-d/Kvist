// A phone app stays open for days: coming back to the front, ask the server which release it serves, and load it when
// it is not the one on the screen. The reload waits for a page with nothing begun: no words or files in the box, no sheet open
// (a payment half made, a key that is shown once).

export async function reloadIfOutdated(isBusy = () => false) {
  const mine = document.querySelector('meta[name="kvist-build"]')?.content;
  if (!mine || mine.startsWith("__")) return;
  try {
    const response = await fetch("/m/build", { cache: "no-store" });
    if (!response.ok) return;
    const live = (await response.text()).trim();
    if (live && live !== mine && !isBusy()) location.reload();
  } catch {
    // Offline: the page that is open keeps working.
  }
}
