// Both documents need the saved colours before their first paint, including history restores.
(() => {
  function applyAppearance() {
    let prefs;
    try {
      prefs = JSON.parse(localStorage.getItem("kvist.cloud.prefs"));
    } catch (error) {
      if (!(error instanceof SyntaxError || error instanceof DOMException)) throw error;
      prefs = null;
    }
    const root = document.documentElement;
    // Match themeOf in theme.js for saved Pixel palettes, before modules load.
    const theme = prefs?.theme;
    if (["light", "paper"].includes(theme)) root.dataset.theme = "light";
    else if (["dark", "dusk", "moss", "ember", "mono"].includes(theme)) root.dataset.theme = "dark";
    else root.dataset.theme = "system";
    root.dataset.motion = prefs?.speed === 0 ? "off" : "on";
  }
  applyAppearance();
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) applyAppearance();
  });
})();
