import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, expect, it, vi } from 'vitest';

// index.html sets the theme before the app loads, and the store sets it again later.
// Both must read the saved settings the same way, or the page flashes in the wrong theme.

const HTML = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../index.html'), 'utf-8');

function themeBeforeTheApp(): string | null {
  const page = new DOMParser().parseFromString(HTML, 'text/html');
  const script = page.querySelector('head script')?.textContent ?? '';
  new Function('document', 'localStorage', script)(page, localStorage);
  return page.documentElement.getAttribute('data-theme');
}

async function themeInTheApp(): Promise<string> {
  vi.resetModules();
  const { useStore } = await import('../src/lib/store/store');
  return useStore.getState().theme;
}

beforeEach(() => localStorage.clear());

it('starts dark on a first visit', async () => {
  expect(themeBeforeTheApp()).toBe('dark');
  expect(await themeInTheApp()).toBe('dark');
});

it.each([
  { theme: 'auto', version: 0, start: 'dark', app: 'dark' },
  { theme: 'auto', version: 1, start: null, app: 'auto' },
  { theme: 'light', version: 0, start: 'light', app: 'light' },
  { theme: 'light', version: 1, start: 'light', app: 'light' },
])('reads a saved $theme of version $version', async ({ theme, version, start, app }) => {
  localStorage.setItem(
    'hachi-store',
    JSON.stringify({ state: { theme, operator: false }, version }),
  );

  expect(themeBeforeTheApp()).toBe(start);
  expect(await themeInTheApp()).toBe(app);
});
