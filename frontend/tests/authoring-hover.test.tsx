import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useStore } from '../src/lib/store/store';
import type { AuthTarget, DiffLine } from '../src/lib/data/types';
import { Authoring } from '../src/features/authoring/Authoring';
import { type CssModules, allRules, shadowed } from './state-rules';

// Regression guard for BB-205: the Authoring screen's Revert button set its resting
// background inline, which beat the hover rule of its class, so it never showed a
// hover. This renders every state of the screen that shows a hover-styled control
// and fails on any element whose inline style shadows one of its classes' state
// rules (the BB-201 check, in state-rules.ts).

vi.mock('../src/lib/data/domains/authoring', () => ({
  loadAuthoring: vi.fn(() => Promise.resolve()),
  loadAuthoringSource: vi.fn(() => Promise.resolve({ source: '', diff: [] })),
  generateAuthoring: vi.fn(() =>
    Promise.resolve({
      diff: [
        ['', 'node deep_research'],
        ['del', '  budget: dense=8 full=4'],
        ['add', '  budget: dense=12 full=6'],
      ],
    }),
  ),
  applyAuthoring: vi.fn(() => Promise.resolve(true)),
  revertAuthoring: vi.fn(() => Promise.resolve()),
  saveAuthoringSource: vi.fn(() => Promise.resolve({ ok: false, message: 'does not parse' })),
}));

// The screen's CSS Modules, for the state rules they add.
const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/authoring/**/*.module.css',
  { eager: true },
);

const INITIAL = useStore.getState();

const TARGETS: AuthTarget[] = [
  { name: 'brain-core.og', path: 'brain-core.og', kind: 'brain', dirty: false },
  { name: 'deep_research.og', path: 'deep_research.og', kind: 'skill', dirty: true },
];

const SOURCE: DiffLine[] = [
  ['', 'node deep_research'],
  ['', '  budget: dense=8 full=4'],
];

function show(state: Partial<ReturnType<typeof useStore.getState>> = {}) {
  useStore.setState({
    authTargets: TARGETS,
    authSource: SOURCE,
    authSel: 'deep_research.og',
    authMode: 'diff',
    authAppliedTarget: null,
    ...state,
  });
  return render(<Authoring />);
}

/** Every finding on the page, after checking at least `min` state-styled elements. */
function findings(container: HTMLElement, min: number): string[] {
  const result = shadowed(container, allRules(MODULES));
  expect(result.checked).toBeGreaterThanOrEqual(min);
  return result.findings;
}

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

describe('Authoring: inline styles must not shadow hover and focus rules (BB-205)', () => {
  it('the targets list and the read-only viewer', () => {
    expect(Object.keys(MODULES).length).toBeGreaterThanOrEqual(10);
    const { container } = show();
    expect(screen.getByRole('button', { name: 'Edit' })).toBeTruthy();
    expect(findings(container, 3)).toEqual([]);
  });

  it('the manual editor and its save error', async () => {
    const { container } = show();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('does not parse')).toBeTruthy();
    expect(findings(container, 4)).toEqual([]);
  });

  it('a generated patch to reject or apply', async () => {
    const { container } = show();
    fireEvent.change(screen.getByLabelText('Describe the change you want'), {
      target: { value: 'raise the budget' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(await screen.findByRole('button', { name: 'Reject' })).toBeTruthy();
    expect(findings(container, 6)).toEqual([]);
  });

  it('an applied patch to revert', async () => {
    const { container } = show({ authAppliedTarget: 'deep_research.og' });
    await act(async () => undefined);
    expect(screen.getByRole('button', { name: 'Revert' })).toBeTruthy();
    expect(findings(container, 4)).toEqual([]);
  });
});
