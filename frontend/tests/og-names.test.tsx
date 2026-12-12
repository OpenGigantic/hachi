import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../src/lib/store/store';
import type { OgNode } from '../src/lib/data/types';
import { OgExplorer } from '../src/features/og/OgExplorer';
import type { CssModules } from './state-rules';
import { moduleDeclarations } from './module-css';

// Regression guard for BB-210: a long node name pushed the OG explorer's kind pill
// out of the detail card, and ran over the token count in the tree. Both names are
// flex items, which by default can't shrink below their longest word.
//
// jsdom has no layout, so this reads the rules that let the names give way, from
// the inline style or the screen's CSS Modules, whichever the element carries.

vi.mock('../src/lib/data/domains/og', () => ({ loadOg: vi.fn(() => Promise.resolve()) }));

const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/og/**/*.module.css',
  { eager: true },
);

const INITIAL = useStore.getState();

const LONG = 'summarize_quarterly_customer_feedback_threads';

const NODES: OgNode[] = [
  { id: 'brain', name: 'brain.og', kind: 'root', index: 12, dense: 140, full: 2140, deps: [LONG] },
  { id: LONG, name: `${LONG}.og`, kind: 'leaf', index: 16, dense: 120, full: 600, deps: [] },
];

/** The value `el` gets for `prop`, from its inline style or its module classes. */
function declared(el: HTMLElement, prop: string): string | undefined {
  return el.style.getPropertyValue(prop) || moduleDeclarations(el, MODULES).get(prop);
}

function show() {
  useStore.setState({
    ogNodes: NODES,
    ogSel: LONG,
    ogView: 'graph',
    reconnecting: false,
    loaded: { ...INITIAL.loaded, og: true },
  });
  return render(<OgExplorer />);
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('OG explorer with a long node name (BB-210)', () => {
  it('wraps the name in the detail card, so the kind pill stays in the card', () => {
    show();
    const name = screen.getByText(`${LONG}.og`, { selector: 'span' });
    expect(['0', '0px']).toContain(declared(name, 'min-width'));
    expect(declared(name, 'overflow-wrap')).toBe('anywhere');
  });

  it('ends the name in the tree with an ellipsis, so the token count stays in view', () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Tree' }));
    const row = screen.getByText('600t').parentElement;
    if (!row) throw new Error('no tree row');
    const name = row.querySelector<HTMLElement>(':scope > span:nth-of-type(2)');
    if (!name) throw new Error('no name in the tree row');
    expect(name.textContent).toBe(`${LONG}.og`);
    expect(['0', '0px']).toContain(declared(name, 'min-width'));
    expect(declared(name, 'overflow')).toBe('hidden');
    expect(declared(name, 'text-overflow')).toBe('ellipsis');
    expect(declared(name, 'white-space')).toBe('nowrap');
  });
});
