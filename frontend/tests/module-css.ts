import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import type { CssModules } from './state-rules';

// Reads the rules a rendered element gets from CSS Modules, for layout guards that
// jsdom can't measure. Lives outside `src/` for the reason in interactive-css.test.ts
// (BB-76): it reads stylesheets from disk.

const HERE = dirname(fileURLToPath(import.meta.url));

/** A stylesheet's text without comments; `path` is relative to `tests/`. */
export function stylesheet(path: string): string {
  return readFileSync(join(HERE, path), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '');
}

/** The top-level rule body for `.name` in `css`, or null. */
export function ruleBody(css: string, name: string): string | null {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(?:^|[\\s}])\\.${escaped}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? null;
}

/** The body of the rule in `css` whose selector is exactly `selector`, or null. */
export function selectorBody(css: string, selector: string): string | null {
  for (const [, sel, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (sel.trim().replace(/\s+/g, ' ') === selector) return body;
  }
  return null;
}

/** The `@media (max-width: 767px)` block of `css`, or an empty string. */
export function phoneBlock(css: string): string {
  return mediaBlock(css, '(max-width: 767px)');
}

/** The body of the first `@media <query>` block of `css`, or an empty string. */
export function mediaBlock(css: string, query: string): string {
  const start = css.indexOf(`@media ${query}`);
  if (start < 0) return '';
  let depth = 0;
  for (let i = css.indexOf('{', start); i < css.length; i += 1) {
    if (css[i] === '{') depth += 1;
    if (css[i] === '}') depth -= 1;
    if (depth === 0) return css.slice(css.indexOf('{', start) + 1, i);
  }
  return '';
}

/** Outside any media query, the declarations `el` gets from the module classes it carries. */
export function moduleDeclarations(el: Element, modules: CssModules): Map<string, string> {
  const out = new Map<string, string>();
  for (const [path, mod] of Object.entries(modules)) {
    const css = stylesheet(path).replace(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, '');
    // Vitest's module objects answer lookups by name but list no keys, so the names
    // come from the stylesheet.
    for (const [, name] of css.matchAll(/(?:^|[\s}])\.([A-Za-z_][\w-]*)\s*\{/g)) {
      if (!el.classList.contains(mod.default[name])) continue;
      const body = ruleBody(css, name) ?? '';
      for (const [, prop, value] of body.matchAll(/([\w-]+)\s*:\s*([^;]+);/g)) {
        out.set(prop, value.trim());
      }
    }
  }
  return out;
}
