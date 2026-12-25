import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { ActivityButton } from '../src/features/activity/ActivityButton';
import { ActivityPanel } from '../src/features/activity/ActivityPanel';
import { ActivitySheet } from '../src/features/activity/ActivitySheet';
import { ActivityToggle } from '../src/features/activity/ActivityToggle';
import { finished, initApprovals, routines, runs } from '../src/lib/data/fixtures';
import { useStore } from '../src/lib/store/store';
import { type CssModules, allRules, shadowed, stateRules } from './state-rules';

// Regression guard for BB-201: an inline style beats a class's `:hover` or `:focus`
// rule. The activity panel sets a few colors inline at runtime (the status dot, a
// run's progress), so this checks none of them shadows a state rule.

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => () => undefined,
  Link: ({ to, className, children }: { to: string; className?: string; children: ReactNode }) => (
    <a href={to} className={className}>
      {children}
    </a>
  ),
}));

const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/activity/**/*.module.css',
  { eager: true },
);

const ROUND_BUTTON: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/components/ui/RoundIconButton.module.css',
  { eager: true },
);

const INITIAL = useStore.getState();

describe('Activity: inline styles must not shadow hover and focus rules (BB-201)', () => {
  afterEach(() => {
    cleanup();
    useStore.setState(INITIAL, true);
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

  it('every hover rule in the panel and its toggle can apply', () => {
    useStore.setState({ approvals: initApprovals(), runs, routines, finished, streaming: false });
    const decide = () => undefined;
    const { container } = render(
      <>
        <ActivityToggle open={false} onToggle={decide} controls="activity" />
        <ActivityPanel
          id="activity"
          onAllowOnce={decide}
          onAlwaysAllow={decide}
          onDecline={decide}
        />
      </>,
    );
    fireEvent.click(screen.getAllByRole('button', { name: /wants to/ })[0]);

    const { findings, checked } = shadowed(container, allRules(MODULES));
    expect(Object.keys(MODULES)).toHaveLength(4);
    expect(checked).toBeGreaterThanOrEqual(6);
    expect(findings).toEqual([]);
  });

  it('every hover rule in the phone sheet and its button can apply', () => {
    useStore.setState({ approvals: initApprovals(), runs, routines, finished, streaming: false });
    const decide = () => undefined;
    render(
      <>
        <ActivityButton open onOpen={decide} controls="activity" />
        <ActivitySheet
          id="activity"
          onClose={decide}
          onAllowOnce={decide}
          onAlwaysAllow={decide}
          onDecline={decide}
        />
      </>,
    );
    fireEvent.click(screen.getAllByRole('button', { name: /wants to/ })[0]);

    // The sheet renders outside the app, straight into the body.
    const { findings, checked } = shadowed(
      document.body,
      allRules({ ...MODULES, ...ROUND_BUTTON }),
    );
    expect(Object.keys(ROUND_BUTTON)).toHaveLength(1);
    expect(checked).toBeGreaterThanOrEqual(6);
    expect(findings).toEqual([]);
  });

  it('underlines the panel links on hover, like any link (BB-86)', () => {
    const panel = MODULES['../src/features/activity/ActivityPanel.module.css'].default;
    expect(allRules(MODULES).get(panel.link)?.get('hover')).toContain('text-decoration');
  });
});
