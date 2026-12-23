import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { runs, spendModels, spendTidies, spendTurns } from '../src/lib/data/fixtures';
import { useStore } from '../src/lib/store/store';
import { Work } from '../src/routes/work';

// Guards for small fixes on the Work route. They sit beside work-hover.test.tsx
// because a test file in `src/routes` would be picked up as a route.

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

const INITIAL = useStore.getState();

afterEach(() => {
  cleanup();
  useStore.setState(INITIAL, true);
});

it('moves focus with the Work selection when an arrow key wraps the tab list', () => {
  useStore.setState({ workFilter: 'active', operator: false });
  render(<Work />);
  const first = screen.getByRole('tab', { selected: true });
  first.focus();
  fireEvent.keyDown(first, { key: 'ArrowLeft' });
  expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Spend', selected: true }));
});

it('keeps an available tab selected after you turn off operator view on Activity', () => {
  useStore.setState({ workFilter: 'activity', operator: false });
  render(<Work />);
  expect(screen.getByRole('tab', { name: /Active/, selected: true })).toBeTruthy();
  expect(screen.getByRole('tabpanel').getAttribute('aria-labelledby')).toBe('work-tab-active');
});

describe('Work: an empty Routines tab (BB-451)', () => {
  function showNoRoutines(composer: string) {
    const loaded = { ...useStore.getState().loaded, work: true };
    useStore.setState({ workFilter: 'routines', routines: [], loaded, composer });
    render(<Work />);
    fireEvent.click(screen.getByRole('button', { name: 'set up a routine' }));
  }

  it('starts the message that sets up a routine, for you to finish', () => {
    showNoRoutines('');
    expect(useStore.getState().composer).toBe('Every weekday at 8:00, ');
  });

  it('keeps a message that you have begun', () => {
    showNoRoutines('Half a thought');
    expect(useStore.getState().composer).toBe('Half a thought');
  });
});

describe('Work: Spend tab text (BB-276, BB-286)', () => {
  function showSpend() {
    useStore.setState({ workFilter: 'spend', spendTurns, spendTidies, spendModels });
    return render(<Work />);
  }

  it('shows the "free" cost in the success text color, which holds 4.5:1 on the card', () => {
    showSpend();
    expect(screen.getByText('free').style.color).toBe('var(--hachi-success-fg)');
  });

  it('shows the reclaimed total at medium weight, not bold', () => {
    const { container } = showSpend();
    const total = within(screen.getByText(/tokens this session/)).getByText('226K');
    expect(total.tagName).toBe('SPAN');
    expect(total.getAttribute('style')).toContain('font: 500 13px var(--font-mono)');
    expect(container.querySelector('b, strong')).toBeNull();
  });
});

describe('Work: task rows on a phone (BB-279)', () => {
  it('marks each row and its title for the phone rules in responsive.css', () => {
    useStore.setState({
      runs,
      workFilter: 'active',
      selectedWork: null,
      loaded: { ...useStore.getState().loaded, work: true },
    });
    const { container } = render(<Work />);

    const rows = container.querySelectorAll('.hachi-runcard-home');
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      expect(row.classList.contains('hachi-work-row')).toBe(true);
      const title = row.querySelector(':scope > div');
      expect(title?.getAttribute('style')).toContain('var(--hachi-work-title-basis, 0%)');
    }
  });
});

it('says why a run of a routine did not complete, and what it cost if that is known (BB-410)', () => {
  const problem = 'send_email: It sends data out.';
  const routine = {
    id: 1,
    title: 'Morning briefing',
    schedule: 'every day at 08:00',
    next: 'in 3h',
    cost: 0,
    paused: false,
    runHistory: [
      { when: '2h ago', cost: null, ok: false, problem },
      { when: 'Tue 08:00', cost: 0.25, ok: true },
    ],
  };
  useStore.setState({
    routines: [routine],
    workFilter: 'routines',
    selectedWork: null,
    loaded: { ...useStore.getState().loaded, work: true },
  });
  render(<Work />);
  fireEvent.click(screen.getByText('Morning briefing'));

  expect(screen.getByText(`2h ago: ${problem}`)).toBeTruthy();
  expect(screen.getByRole('img', { name: 'Failed' })).toBeTruthy();
  expect(screen.getByText('Tue 08:00')).toBeTruthy();
  expect(screen.getByText('$0.25')).toBeTruthy();
});
