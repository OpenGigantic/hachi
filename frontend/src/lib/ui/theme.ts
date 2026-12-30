/** The look you chose; `auto` follows the system. */
export type Theme = 'dark' | 'light' | 'auto';

export const DEFAULT_THEME: Theme = 'dark';

/** The version of the settings saved in the browser. `index.html` reads it too. */
export const SAVED_VERSION = 1;

/**
 * Bring settings saved by an older version up to date.
 *
 * Version 0 started everyone on `auto`, so it doesn't say that you chose it.
 */
export function migrateSaved<Saved extends { theme: Theme }>(saved: Saved, version: number): Saved {
  if (version >= SAVED_VERSION || saved.theme !== 'auto') return saved;
  return { ...saved, theme: DEFAULT_THEME };
}

/** Show the page in a theme. Without the attribute, the stylesheet follows the system. */
export function applyTheme(theme: Theme) {
  if (theme === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', theme);
}
