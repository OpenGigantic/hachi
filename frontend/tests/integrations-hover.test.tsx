import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../src/lib/store/store';
import { Integrations } from '../src/features/integrations/Integrations';
import { integrations } from '../src/lib/data/fixtures';
import { allRules, shadowed } from './state-rules';

// Regression guard for BB-340 (the BB-201 pattern): the integration card's main button
// set `background` inline, so its `:hover` rule never applied.

vi.mock('../src/lib/data/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/lib/data/client')>();
  return { ...actual, USE_MOCKS: true };
});

const modules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/integrations/**/*.module.css',
  { eager: true },
);

describe('Integrations: inline styles must not shadow hover rules (BB-340)', () => {
  afterEach(cleanup);

  it('every hover rule on the screen can apply', () => {
    useStore.setState({
      integrations,
      loaded: { ...useStore.getState().loaded, integrations: true },
    });
    const { container } = render(<Integrations />);
    expect(screen.getByRole('button', { name: 'Add MCP server' })).toBeTruthy();
    const { findings, checked } = shadowed(container, allRules(modules));
    expect(checked).toBeGreaterThan(0);
    expect(findings).toEqual([]);
  });
});
