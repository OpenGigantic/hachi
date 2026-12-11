import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { useStore } from '../src/lib/store/store';
import {
  finished,
  initApprovals,
  integrations,
  routines,
  runs,
  sessions,
} from '../src/lib/data/fixtures';
import { Home } from '../src/features/home/Home';

// Regression guard for BB-201: an inline style beats a class's `:hover` or `:focus`
// rule, so when an element sets inline the same property its state rule changes,
// the hover or focus effect never shows. Home had six: the run card's border, the
// starter chips, the Ask Hachi button, both first-run buttons, and the ask input's
// focus border. This renders Home and fails on any element whose inline style
// shadows a state rule of one of its classes.
//
// Lives outside `src/` for the reason in interactive-css.test.ts (BB-76): it reads
// the stylesheets from disk, which needs `node:fs`.

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => () => undefined }));

const HERE = dirname(fileURLToPath(import.meta.url));
const STYLES = join(HERE, '..', 'src', 'styles');
const CSS = readdirSync(STYLES)
  .filter((f) => f.endsWith('.css'))
  .map((f) => readFileSync(join(STYLES, f), 'utf-8'))
  .join('\n');

// Home's CSS Modules. Vitest renders a module class as `_<name>_<hash>`, so each
// file's rules are keyed by the names its imported module object gives back.
const MODULES = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/home/**/*.module.css',
  { eager: true },
);

const STATES = ['hover', 'focus', 'focus-visible', 'active'];

/** Map each class to the properties its interaction-state rules set, keyed by state. */
function stateRules(rawCss: string): Map<string, Map<string, Set<string>>> {
  const css = rawCss.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = new Map<string, Map<string, Set<string>>>();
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

/** State rules from the global stylesheets and from Home's modules, keyed by rendered class name. */
function allRules(): Map<string, Map<string, Set<string>>> {
  const rules = stateRules(CSS);
  for (const [path, mod] of Object.entries(MODULES)) {
    for (const [name, byState] of stateRules(readFileSync(join(HERE, path), 'utf-8'))) {
      rules.set(mod.default[name], byState);
    }
  }
  return rules;
}

/** True when setting `inline` also sets `state` (same property, or one is the other's shorthand). */
function overlaps(inline: string, state: string): boolean {
  if (inline === 'border-radius' || state === 'border-radius') return inline === state;
  return inline === state || inline.startsWith(`${state}-`) || state.startsWith(`${inline}-`);
}

/** Every inline declaration that shadows a state rule, plus how many state-styled elements were seen. */
function shadowed(root: Element, rules: Map<string, Map<string, Set<string>>>) {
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

const LIVE = {
  runs,
  routines,
  finished,
  integrations,
  sessions,
  streaming: false,
  approvals: [...initApprovals(), ...initApprovals().map((a) => ({ ...a, id: a.id + 100 }))],
};

describe('Home: inline styles must not shadow hover and focus rules (BB-201)', () => {
  afterEach(cleanup);

  it('loaded the stylesheets and parses their state rules', () => {
    expect(CSS.length).toBeGreaterThan(1000);
    const rules = stateRules(CSS);
    expect(rules.get('hachi-starter-chip')?.get('hover')).toContain('background');
    expect(Object.keys(MODULES).length).toBeGreaterThanOrEqual(5);
  });

  it('flags an inline property that a state rule also sets (negative control)', () => {
    const rules = stateRules(
      '.chip:hover { background: red; } .field:focus { border-color: red; }',
    );
    const el = document.createElement('div');
    el.innerHTML =
      '<button class="chip" style="background: blue; border-radius: 4px;"></button>' +
      '<input class="field" style="border: 1px solid blue; border-radius: 4px;" />' +
      '<button class="chip" style="color: blue;"></button>';
    expect(shadowed(el, rules).findings).toEqual([
      '.chip:hover background is shadowed by inline background',
      '.field:focus border-color is shadowed by inline border',
    ]);
  });

  it('every hover and focus rule on Home can apply', () => {
    useStore.setState(LIVE);
    const { container } = render(<Home />);
    const home = MODULES['../src/features/home/Home.module.css'].default;
    expect(container.querySelector(`.${home.header}`)).not.toBeNull();
    const { findings, checked } = shadowed(container, allRules());
    expect(LIVE.approvals.length).toBeGreaterThan(3);
    expect(checked).toBeGreaterThanOrEqual(8);
    expect(findings).toEqual([]);
  });

  it('every hover rule on the first-run panel can apply', () => {
    useStore.setState({ ...LIVE, sessions: [], runs: [] });
    const { container } = render(<Home />);
    expect(container.textContent).toContain('Start your first task');
    const { findings } = shadowed(container, allRules());
    expect(findings).toEqual([]);
  });
});
