import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

// The check behind the hover and focus regression guards (BB-201): an inline style
// beats a class's `:hover` or `:focus` rule, so an element that sets inline the same
// property its state rule changes never shows that state. These find each class's
// state rules and the inline declarations that shadow them.
//
// Lives outside `src/` for the reason in interactive-css.test.ts (BB-76): it reads
// the stylesheets from disk, which needs `node:fs`.

const HERE = dirname(fileURLToPath(import.meta.url));
const STYLES = join(HERE, '..', 'src', 'styles');

/** Every global stylesheet in `src/styles`, joined. */
export const GLOBAL_CSS = readdirSync(STYLES)
  .filter((f) => f.endsWith('.css'))
  .map((f) => readFileSync(join(STYLES, f), 'utf-8'))
  .join('\n');

/** CSS Modules loaded with an eager `import.meta.glob` from a test file in `tests/`. */
export type CssModules = Record<string, { default: Record<string, string> }>;

/** For each class, the properties its interaction-state rules set, keyed by state. */
export type StateRules = Map<string, Map<string, Set<string>>>;

const STATES = ['hover', 'focus', 'focus-visible', 'active'];

/** Map each class to the properties its interaction-state rules set, keyed by state. */
export function stateRules(rawCss: string): StateRules {
  const css = rawCss.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules: StateRules = new Map();
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const props = [...body.matchAll(/(?:^|;)\s*([\w-]+)\s*:/g)].map((m) => m[1]);
    for (const part of selector.split(',')) {
      const m = /^\.([\w-]+)((?::[\w-]+(?:\([^)]*\))?)+)$/.exec(part.trim());
      if (!m) continue;
      const pseudos = [...m[2].matchAll(/:([\w-]+)/g)].map((p) => p[1]);
      const state = pseudos.find((p) => STATES.includes(p));
      if (!state) continue;
      const byState = rules.get(m[1]) ?? new Map<string, Set<string>>();
      const set = byState.get(state) ?? new Set<string>();
      for (const p of props) set.add(p);
      byState.set(state, set);
      rules.set(m[1], byState);
    }
  }
  return rules;
}

/**
 * State rules from the global stylesheets and from `modules`, keyed by rendered class name.
 *
 * Vitest renders a module class as `_<name>_<hash>`, so each module file's rules are
 * keyed by the names its imported module object gives back.
 */
export function allRules(modules: CssModules): StateRules {
  const rules = stateRules(GLOBAL_CSS);
  for (const [path, mod] of Object.entries(modules)) {
    for (const [name, byState] of stateRules(readFileSync(join(HERE, path), 'utf-8'))) {
      rules.set(mod.default[name], byState);
    }
  }
  return rules;
}

/** True when setting `inline` also sets `state` (same property, or one is the other's shorthand). */
export function overlaps(inline: string, state: string): boolean {
  if (inline === 'border-radius' || state === 'border-radius') return inline === state;
  return inline === state || inline.startsWith(`${state}-`) || state.startsWith(`${inline}-`);
}

/** Every inline declaration that shadows a state rule, plus how many state-styled elements were seen. */
export function shadowed(root: Element, rules: StateRules) {
  const findings: string[] = [];
  let checked = 0;
  for (const el of [root, ...root.querySelectorAll('*')]) {
    const inline = (el.getAttribute('style') ?? '')
      .split(';')
      .map((d) => d.split(':')[0].trim())
      .filter(Boolean);
    for (const cls of el.classList) {
      const byState = rules.get(cls);
      if (!byState) continue;
      checked += 1;
      for (const [state, props] of byState) {
        for (const p of props) {
          for (const q of inline) {
            if (overlaps(q, p)) findings.push(`.${cls}:${state} ${p} is shadowed by inline ${q}`);
          }
        }
      }
    }
  }
  return { findings, checked };
}
