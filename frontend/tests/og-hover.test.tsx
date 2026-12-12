import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../src/lib/store/store';
import type { OgNode } from '../src/lib/data/types';
import { OgExplorer } from '../src/features/og/OgExplorer';
import { type CssModules, GLOBAL_CSS, allRules, shadowed } from './state-rules';
import { stylesheet } from './module-css';

// Regression guards for the OG explorer's interaction states.
// BB-211: each graph node draws a focus ring, hidden until keyboard focus, but no
// stylesheet had a rule to show it, so focus looked exactly like a mouse hover.
// BB-212: the connection chips set their resting background inline, which beat the
// hover rule of their class (the BB-201 pattern), so they never showed a hover.

vi.mock('../src/lib/data/domains/og', () => ({ loadOg: vi.fn(() => Promise.resolve()) }));

// The screen's CSS Modules, for the rules they add.
const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/og/**/*.module.css',
  { eager: true },
);

const INITIAL = useStore.getState();

const NODES: OgNode[] = [
  {
    id: 'brain',
    name: 'brain.og',
    kind: 'root',
    index: 12,
    dense: 140,
    full: 2140,
    deps: ['deep_research'],
  },
  {
    id: 'deep_research',
    name: 'deep_research.og',
    kind: 'skill',
    index: 38,
    dense: 410,
    full: 1980,
    deps: ['web_search'],
  },
  {
    id: 'web_search',
    name: 'web_search.og',
    kind: 'leaf',
    index: 22,
    dense: 180,
    full: 760,
    deps: [],
  },
];

function show(ogSel = 'deep_research') {
  useStore.setState({
    ogNodes: NODES,
    ogSel,
    ogView: 'graph',
    reconnecting: false,
    loaded: { ...INITIAL.loaded, og: true },
  });
  return render(<OgExplorer />);
}

/**
 * True when a stylesheet rule shows `ring` while its node has keyboard focus: a
 * `:focus-visible` selector ending in one of the ring's classes, setting `opacity: 1`.
 */
function focusRingRule(ring: Element): boolean {
  const sheets: [string, (name: string) => string | undefined][] = [[GLOBAL_CSS, (n) => n]];
  for (const [path, mod] of Object.entries(MODULES)) {
    sheets.push([stylesheet(path), (n) => mod.default[n]]);
  }
  for (const [raw, rendered] of sheets) {
    const css = raw.replace(/\/\*[\s\S]*?\*\//g, '');
    for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
      if (!/(?:^|;)\s*opacity\s*:\s*1\s*(?:;|$)/.test(body.trim())) continue;
      for (const part of selector.split(',')) {
        const last = /\.([\w-]+)\s*$/.exec(part.trim());
        const name = last ? rendered(last[1]) : undefined;
        if (part.includes(':focus-visible') && name && ring.classList.contains(name)) return true;
      }
    }
  }
  return false;
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('OG explorer: the focus ring shows on keyboard focus (BB-211)', () => {
  it('finds a rule only when it targets the ring under :focus-visible', () => {
    const ring = document.createElement('div');
    ring.className = 'probe-ring';
    expect(focusRingRule(ring)).toBe(false);
  });

  it('has a :focus-visible rule that shows each node’s ring', () => {
    show();
    const node = screen.getByRole('button', { name: /^deep_research\.og \(skill\)/ });
    const ring = node.querySelector(':scope > circle');
    if (!ring) throw new Error('no focus ring');
    expect(ring.getAttribute('opacity')).toBe('0');
    expect(focusRingRule(ring)).toBe(true);
  });
});

describe('OG explorer: inline styles must not shadow hover and focus rules (BB-212)', () => {
  /** Every finding on the page, after checking at least `min` state-styled elements. */
  function findings(container: HTMLElement, min: number): string[] {
    const result = shadowed(container, allRules(MODULES));
    expect(result.checked).toBeGreaterThanOrEqual(min);
    return result.findings;
  }

  it('the graph and the detail cards, with chips both ways', () => {
    expect(Object.keys(MODULES).length).toBeGreaterThanOrEqual(14);
    const { container } = show();
    expect(screen.getByRole('button', { name: 'web_search.og 22t' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'brain.og' })).toBeTruthy();
    expect(findings(container, 2)).toEqual([]);
  });

  it('the tree, with its selected row', () => {
    const { container } = show();
    fireEvent.click(screen.getByRole('button', { name: 'Tree' }));
    expect(findings(container, 5)).toEqual([]);
  });
});
