import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { useStore } from '../src/lib/store/store';
import type { AuthTarget, DiffLine } from '../src/lib/data/types';
import { Authoring } from '../src/features/authoring/Authoring';
import type { CssModules } from './state-rules';

// Regression guard for BB-204: on a phone, the Authoring grid stacks into one
// column. A bare `1fr` track is `minmax(auto, 1fr)`, so the column can't shrink
// below its widest unbreakable content: a code line (`white-space: pre`) or a long
// target name (`nowrap`). That pushed the viewer and the generate panel past the
// right edge, hiding Edit, Generate, Reject, and Apply. The desktop grid already
// uses `minmax(0, 1fr)` for its flexible column for this reason. Inside the column,
// the viewer's file name and the patch summary must give way to their buttons too.
//
// jsdom has no layout, so this reads the rules that make room from the screen's
// CSS Modules, for the elements that carry them. Lives outside `src/` for the
// reason in interactive-css.test.ts (BB-76): it reads stylesheets from disk.

vi.mock('../src/lib/data/domains/authoring', () => ({
  loadAuthoring: vi.fn(() => Promise.resolve()),
  loadAuthoringSource: vi.fn(() => Promise.resolve({ source: '', diff: [] })),
  generateAuthoring: vi.fn(() =>
    Promise.resolve({
      diff: [
        ['', 'node deep_research'],
        ['add', '  budget: dense=12 full=6'],
      ],
    }),
  ),
  applyAuthoring: vi.fn(() => Promise.resolve(true)),
  revertAuthoring: vi.fn(() => Promise.resolve()),
  saveAuthoringSource: vi.fn(() => Promise.resolve({ ok: true })),
}));

const HERE = dirname(fileURLToPath(import.meta.url));

// The screen's CSS Modules. Vitest renders a module class as `_<name>_<hash>`, so
// each file's rules are found by the names its imported module object gives back.
const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/authoring/**/*.module.css',
  { eager: true },
);

const INITIAL = useStore.getState();

const TARGETS: AuthTarget[] = [
  { name: 'deep_research.og', path: 'deep_research.og', kind: 'skill', dirty: false },
];

const SOURCE: DiffLine[] = [['', 'node deep_research']];

/** A stylesheet's text without comments. */
function stylesheet(path: string): string {
  return readFileSync(join(HERE, path), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '');
}

/** The top-level rule body for `.name` in `css`, or null. */
function ruleBody(css: string, name: string): string | null {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(?:^|[\\s}])\\.${escaped}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? null;
}

/** The `@media (max-width: 767px)` block of `css`, or an empty string. */
function phoneBlock(css: string): string {
  const start = css.indexOf('@media (max-width: 767px)');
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
function moduleDeclarations(el: Element): Map<string, string> {
  const out = new Map<string, string>();
  for (const [path, mod] of Object.entries(MODULES)) {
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

/** True when every flexible track of a `grid-template-columns` value has a zero minimum. */
function shrinks(columns: string): boolean {
  const tracks = columns.replace(/\s*!important\s*$/, '').match(/minmax\([^)]*\)|\S+/g) ?? [];
  return tracks.every((t) => !/\dfr\b/.test(t) || /^minmax\(\s*0(px)?\s*,/.test(t));
}

function show() {
  useStore.setState({
    authTargets: TARGETS,
    authSource: SOURCE,
    authSel: 'deep_research.og',
    authMode: 'diff',
    authAppliedTarget: null,
  });
  return render(<Authoring />);
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('Authoring on a phone (BB-204)', () => {
  it('tells a shrinkable track from one held open by its content', () => {
    expect(shrinks('minmax(0, 1fr) !important')).toBe(true);
    expect(shrinks('260px minmax(0,1fr)')).toBe(true);
    expect(shrinks('1fr !important')).toBe(false);
    expect(shrinks('minmax(auto, 1fr)')).toBe(false);
  });

  it('lets the stacked grid column shrink below its widest line', () => {
    const css = '../src/features/authoring/Authoring.module.css';
    const grid = ruleBody(phoneBlock(stylesheet(css)), 'grid');
    const columns = /grid-template-columns:\s*([^;]+);/.exec(grid ?? '');
    expect(columns).not.toBeNull();
    expect(shrinks(columns?.[1] ?? '')).toBe(true);
    const { container } = show();
    const rendered = MODULES[css].default.grid;
    expect(container.querySelector(`.${rendered}`)).not.toBeNull();
  });

  it('lets the open file name shrink, so the mode toggle and Edit stay in view', () => {
    show();
    const header = screen.getByRole('button', { name: 'Edit' }).parentElement;
    if (!header) throw new Error('no viewer header');
    const name = moduleDeclarations(within(header).getByText('deep_research.og'));
    expect(name.get('min-width')).toBe('0');
    expect(name.get('overflow')).toBe('hidden');
    expect(name.get('text-overflow')).toBe('ellipsis');
    expect(name.get('white-space')).toBe('nowrap');
  });

  it('moves the patch actions to their own line when the summary needs the room', async () => {
    show();
    fireEvent.change(screen.getByLabelText('Describe the change you want'), {
      target: { value: 'raise the budget' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    const text = await screen.findByText('+1 −0 lines · deep_research.og');
    const row = text.parentElement;
    if (!row) throw new Error('no summary row');
    expect(moduleDeclarations(row).get('flex-wrap')).toBe('wrap');
    expect(moduleDeclarations(text).get('min-width')).toBe('0');
    expect(moduleDeclarations(text).get('overflow-wrap')).toBe('anywhere');
  });
});
