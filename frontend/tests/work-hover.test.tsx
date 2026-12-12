import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { finished, routines, runs } from '../src/lib/data/fixtures';
import { useStore } from '../src/lib/store/store';
import { Work } from '../src/routes/work';
import { allRules, shadowed } from './state-rules';

// Regression guard for BB-215 (the BB-201 pattern): the Work screen's cards use
// `.hachi-runcard-home`, whose `:hover` rule sets `border-color`, while each card
// also set `border` inline so the hover border never showed. This renders Work
// with items and fails on any element whose inline style shadows a state rule.

vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-router')>();
  return {
    ...actual,
    useNavigate: () => () => undefined,
  };
});

vi.mock('../src/lib/data/domains/work', () => ({
  loadWork: vi.fn(() => Promise.resolve()),
  pauseRoutineLive: vi.fn(() => Promise.resolve()),
  deleteRoutineLive: vi.fn(() => Promise.resolve()),
  isDurableRun: vi.fn(() => false),
  wakeDurableRunLive: vi.fn(() => Promise.resolve()),
  cancelDurableRunLive: vi.fn(() => Promise.resolve()),
  runRoutineNowLive: vi.fn(() => Promise.resolve()),
}));

vi.mock('../src/lib/data/domains/spend', () => ({
  loadSpend: vi.fn(() => Promise.resolve()),
}));

vi.mock('../src/lib/data/domains/operator', () => ({
  loadOperator: vi.fn(() => Promise.resolve()),
}));

describe('Work: inline styles must not shadow hover and focus rules (BB-215)', () => {
  afterEach(cleanup);

  it('every hover and focus rule on Work cards can apply', () => {
    useStore.setState({
      runs,
      routines,
      finished,
      workFilter: 'routines',
      loaded: {
        ...useStore.getState().loaded,
        work: true,
      },
    });
    const { container } = render(<Work />);
    expect(container.querySelectorAll('.hachi-runcard-home').length).toBeGreaterThan(0);
    const { findings, checked } = shadowed(container, allRules({}));
    expect(checked).toBeGreaterThanOrEqual(1);
    expect(findings).toEqual([]);
  });
});
