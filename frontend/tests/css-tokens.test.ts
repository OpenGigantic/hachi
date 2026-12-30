import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, it } from 'vitest';
import { stylesheet } from './module-css';

// A var() of a name that nothing sets makes its whole declaration invalid, so a padding
// or a radius silently becomes zero. jsdom has no layout, so this reads the stylesheets.

const SRC = join(dirname(fileURLToPath(import.meta.url)), '../src');
const FILES = readdirSync(SRC, { recursive: true, encoding: 'utf-8' });

const STYLES = FILES.filter((path) => path.endsWith('.css')).map((path) => ({
  path,
  css: stylesheet(join('../src', path)),
}));

/** Names that a stylesheet declares, or that a component sets in an inline style. */
const known = new Set([
  ...STYLES.flatMap(({ css }) => [...css.matchAll(/(--[\w-]+)\s*:/g)].map(([, name]) => name)),
  ...FILES.filter((path) => /\.tsx?$/.test(path) && !path.includes('.test.')).flatMap((path) =>
    [...readFileSync(join(SRC, path), 'utf-8').matchAll(/['"](--[\w-]+)['"]/g)].map(
      ([, name]) => name,
    ),
  ),
]);

it('uses only custom properties that exist, or gives a fallback (BB-1493)', () => {
  const missing = STYLES.flatMap(({ path, css }) =>
    [...css.matchAll(/var\(\s*(--[\w-]+)\s*\)/g)]
      .filter(([, name]) => !known.has(name))
      .map(([, name]) => `${path}: ${name}`),
  );

  expect([...new Set(missing)]).toEqual([]);
});
