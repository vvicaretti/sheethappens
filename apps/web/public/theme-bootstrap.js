// Theme bootstrap (design kit §3/§5): resolve the stored override or the OS
// preference BEFORE first paint so the chosen theme never flashes. External
// file because the API's CSP (script-src 'self') blocks inline scripts.
// The React theme toggle (pages/theme.ts) keeps attribute + storage in sync.
(() => {
  try {
    const stored = localStorage.getItem("sheetright-theme");
    const theme =
      stored === "light" || stored === "dark"
        ? stored
        : matchMedia("(prefers-color-scheme: dark)").matches
          ? "dark"
          : "light";
    document.documentElement.dataset.theme = theme;
  } catch {
    document.documentElement.dataset.theme = "light";
  }
})();
