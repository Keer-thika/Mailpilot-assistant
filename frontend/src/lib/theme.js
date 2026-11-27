// Theme choice: "system" follows the OS (the default); "light"/"dark" force it.
// The server stores the choice per user; localStorage only remembers it on this device to avoid a flash.
export const THEMES = [
  { value: "system", label: "System", hint: "Match this device" },
  { value: "light", label: "Light", hint: "Always light" },
  { value: "dark", label: "Dark", hint: "Always dark" },
];

const KEY = "mailpilot.theme";

export function applyTheme(theme, root = document.documentElement) {
  if (theme === "light" || theme === "dark") root.dataset.theme = theme;
  else delete root.dataset.theme;
  try {
    localStorage.setItem(KEY, theme === "light" || theme === "dark" ? theme : "system");
  } catch {
    /* storage unavailable: the theme still applies for this session */
  }
}
