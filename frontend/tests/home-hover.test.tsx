import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, render } from '@testing-library/react';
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
import { type CssModules, GLOBAL_CSS, allRules, shadowed, stateRules } from './state-rules';

// Regression guard for BB-201: an inline style beats a class's `:hover` or `:focus`
// rule, so when an element sets inline the same property its state rule changes,
// the hover or focus effect never shows. Home had six: the run card's border, the
// starter chips, the Ask Hachi button, both first-run buttons, and the ask input's
// focus border. This renders Home and fails on any element whose inline style
// shadows a state rule of one of its classes.
//
// The check itself is in state-rules.ts, which other screens' guards share.

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => () => undefined }));

// Home's CSS Modules, for the state rules they add (see allRules in state-rules.ts).
const MODULES: CssModules = import.meta.glob<{ default: Record<string, string> }>(
  '../src/features/home/**/*.module.css',
  { eager: true },
);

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
    expect(GLOBAL_CSS.length).toBeGreaterThan(1000);
    const rules = stateRules(GLOBAL_CSS);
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
    const { findings, checked } = shadowed(container, allRules(MODULES));
    expect(LIVE.approvals.length).toBeGreaterThan(3);
    expect(checked).toBeGreaterThanOrEqual(8);
    expect(findings).toEqual([]);
  });

  it('every hover rule on the first-run panel can apply', () => {
    useStore.setState({ ...LIVE, sessions: [], runs: [] });
    const { container } = render(<Home />);
    expect(container.textContent).toContain('Start your first task');
    const { findings } = shadowed(container, allRules(MODULES));
    expect(findings).toEqual([]);
  });
});
