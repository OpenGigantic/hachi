import { describe, it, expect, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { GraphLegend } from '../src/features/og/components/GraphLegend';
import type { CssModules } from './state-rules';
import { moduleDeclarations, ruleBody, stylesheet } from './module-css';

// Regression guard for BB-214: on a phone (390px), the OG graph legend's flex row
// did not wrap, so "root (brain)" broke onto two lines away from its dot.

const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/og/**/*.module.css',
  { eager: true },
);

const LEGEND_CSS = '../src/features/og/components/GraphLegend.module.css';

afterEach(() => {
  cleanup();
});

describe('OG explorer graph legend wrapping (BB-214)', () => {
  it('wraps between items in the stylesheet and keeps each item on one line', () => {
    const css = stylesheet(LEGEND_CSS);
    const legend = ruleBody(css, 'legend');
    const item = ruleBody(css, 'item');

    expect(legend).not.toBeNull();
    expect(legend).toMatch(/flex-wrap\s*:\s*wrap\b/);
    expect(legend).toMatch(/row-gap\s*:\s*var\(--space-/);

    expect(item).not.toBeNull();
    expect(item).toMatch(/white-space\s*:\s*nowrap\b/);
  });

  it('applies wrap and nowrap declarations to the rendered legend and items', () => {
    render(<GraphLegend />);
    const item = screen.getByText('root (brain)');
    const legend = item.parentElement;
    if (!legend) throw new Error('no legend container');

    const legendDecl = moduleDeclarations(legend, MODULES);
    const itemDecl = moduleDeclarations(item, MODULES);

    expect(legendDecl.get('flex-wrap')).toBe('wrap');
    expect(legendDecl.get('row-gap')).toMatch(/^var\(--space-/);
    expect(itemDecl.get('white-space')).toBe('nowrap');
  });
});
