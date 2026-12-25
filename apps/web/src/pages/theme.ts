export type ThemeChoice = "light" | "dark";

const STORAGE_KEY = "sheetright-theme";

export function currentTheme(): ThemeChoice {
  const attr = document.documentElement.dataset.theme;
  return attr === "dark" ? "dark" : "light";
}

export function storedTheme(): ThemeChoice | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    return v === "light" || v === "dark" ? v : null;
  } catch {
    return null;
  }
}

/** Resolve the current operating-system preference. */
export function systemTheme(): ThemeChoice {
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** Apply the OS preference without recording it as a user override. */
export function applySystemTheme(): ThemeChoice {
  const theme = systemTheme();
  document.documentElement.dataset.theme = theme;
  return theme;
}

export function applyTheme(theme: ThemeChoice): void {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // storage unavailable (private mode etc.) — the attribute still applies
    // for this session; persistence is best-effort by design
  }
}

/** The header toggle shows the mode it switches TO. */
export function otherTheme(theme: ThemeChoice): ThemeChoice {
  return theme === "dark" ? "light" : "dark";
}
