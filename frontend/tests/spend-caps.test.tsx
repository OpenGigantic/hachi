// BB-1349: what the web UI says about spend caps, against a gateway that stores them.

import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../src/components/shell/Sidebar';
import { RunSurface } from '../src/features/run/components/RunSurface';
import SpendSection from '../src/features/settings/components/sections/SpendSection';
import { startTaskLive } from '../src/lib/data/domains/chat';
import { loadConfig } from '../src/lib/data/domains/config';
import { streamSSE } from '../src/lib/data/sse';
import { useStore } from '../src/lib/store/store';

interface LimitsBody {
  per_task_cap_usd?: number | null;
  daily_cap_usd?: number | null;
}

const gateway = vi.hoisted(() => ({
  taskCap: null as number | null,
  dailyCap: null as number | null,
  spentToday: 0.12,
  isDown: false,
  savedLimits: [] as unknown[],
}));

/** The gateway keeps a cap it isn't sent, and clears one it is sent as 0. */
function storedCap(sent: number | null | undefined, saved: number | null): number | null {
  if (sent === null || sent === undefined) return saved;
  return sent > 0 ? sent : null;
}

vi.mock('../src/lib/data/client', async (original) => ({
  ...(await original<typeof import('../src/lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: vi.fn(async (path: string) => {
    if (gateway.isDown) throw new Error('gateway down');
    if (path === '/config') {
      return {
        permissions: { tier: 'guided' },
        limits: { per_task_cap_usd: gateway.taskCap, daily_cap_usd: gateway.dailyCap },
      };
    }
    if (path === '/spend/daily') {
      return {
        spent_usd: gateway.spentToday,
        daily_cap_usd: gateway.dailyCap,
        task_cap_usd: gateway.taskCap,
        date: '2026-12-23',
        caps: { max_turn_cost_usd: gateway.taskCap, max_daily_cost_usd: gateway.dailyCap },
        cap_variables: {},
        caps_notice: null,
      };
    }
    return path === '/spend' ? {} : [];
  }),
  apiSend: vi.fn(async (_method: string, path: string, body?: LimitsBody) => {
    if (gateway.isDown) throw new Error('gateway down');
    if (path === '/config/limits') {
      gateway.savedLimits.push(body);
      gateway.taskCap = storedCap(body?.per_task_cap_usd, gateway.taskCap);
      gateway.dailyCap = storedCap(body?.daily_cap_usd, gateway.dailyCap);
    }
    return { session_id: 's1', response: '' };
  }),
}));

vi.mock('../src/lib/data/sse', () => ({ streamSSE: vi.fn().mockResolvedValue(undefined) }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...rest}>
      {children}
    </a>
  ),
  useNavigate: () => vi.fn(),
  useLocation: () => ({ pathname: '/' }),
}));

function reloadPage() {
  cleanup();
  useStore.setState(useStore.getInitialState(), true);
}

async function openSidebar() {
  await loadConfig();
  render(<Sidebar />);
}

async function openSpendSettings() {
  await loadConfig();
  render(<SpendSection />);
}

/** Click the cap's value, type an amount, and press Enter. */
function enterCap(label: string, amount: string) {
  fireEvent.click(screen.getByLabelText(label));
  fireEvent.change(screen.getByLabelText(label), { target: { value: amount } });
  fireEvent.keyDown(screen.getByLabelText(label), { key: 'Enter' });
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  Object.assign(gateway, {
    taskCap: null,
    dailyCap: null,
    spentToday: 0.12,
    isDown: false,
    savedLimits: [],
  });
});

afterEach(() => {
  reloadPage();
  vi.unstubAllGlobals();
});

describe("Sidebar: today's spend (BB-1349)", () => {
  it('says there is no daily cap when none is set', async () => {
    await openSidebar();

    expect(screen.queryByText(/\$5\.00/)).toBeNull();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByText('today, no daily cap')).toBeVisible();
    expect(
      screen.getByRole('button', { name: "Today's spend: $0.12, no daily cap" }),
    ).toHaveTextContent('$0.12');
  });

  it('measures the spend against the daily cap when one is set', async () => {
    gateway.dailyCap = 2.5;
    await openSidebar();

    expect(
      screen.getByRole('button', { name: "Today's budget: $0.12 spent of $2.50" }),
    ).toHaveTextContent('$0.12');
    expect(screen.getByText('of $2.50 today')).toBeVisible();
    expect(
      screen.getByRole('progressbar', { name: 'Budget used: $0.12 of $2.50' }),
    ).toHaveAttribute('aria-valuenow', '5');
  });

  it('shows no amounts before the gateway answers', () => {
    render(<Sidebar />);

    expect(screen.queryByText(/\$\d/)).toBeNull();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByRole('button', { name: "Today's spend: not loaded" })).toHaveTextContent(
      "Today's spend: not loaded",
    );
  });

  it('shows no amounts when the gateway cannot be reached', async () => {
    gateway.isDown = true;
    await openSidebar();

    expect(screen.queryByText(/\$\d/)).toBeNull();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByRole('button', { name: "Today's spend: not loaded" })).toBeVisible();
  });
});

describe('Settings: spend caps (BB-1349)', () => {
  it('shows that no cap is set', async () => {
    await openSpendSettings();

    expect(screen.getByLabelText('Per-task cap')).toHaveTextContent('No cap');
    expect(screen.getByLabelText('Daily cap')).toHaveTextContent('No cap');
    expect(screen.getByText('$0.12 today, no daily cap')).toBeVisible();
  });

  it('saves only the cap you changed', async () => {
    await openSpendSettings();
    enterCap('Per-task cap', '2');

    await waitFor(() => expect(gateway.taskCap).toBe(2));
    expect(gateway.savedLimits).toEqual([{ per_task_cap_usd: 2 }]);
    expect(gateway.dailyCap).toBeNull();
  });

  it('keeps showing a saved cap after a reload', async () => {
    await openSpendSettings();
    enterCap('Daily cap', '4');
    await waitFor(() => expect(gateway.savedLimits).toEqual([{ daily_cap_usd: 4 }]));
    expect(screen.getByText('$0.12 of $4.00 today')).toBeVisible();

    reloadPage();
    await openSpendSettings();

    expect(screen.getByLabelText('Daily cap')).toHaveTextContent('$4.00');
    expect(screen.getByLabelText('Per-task cap')).toHaveTextContent('No cap');
  });

  it('removes a cap, and shows none after a reload', async () => {
    Object.assign(gateway, { taskCap: 1, dailyCap: 4 });
    await openSpendSettings();
    fireEvent.click(screen.getByRole('button', { name: 'Remove daily cap' }));

    await waitFor(() => expect(gateway.savedLimits).toEqual([{ daily_cap_usd: 0 }]));
    expect(screen.getByLabelText('Daily cap')).toHaveTextContent('No cap');

    reloadPage();
    await openSpendSettings();

    expect(screen.getByLabelText('Daily cap')).toHaveTextContent('No cap');
    expect(screen.getByLabelText('Per-task cap')).toHaveTextContent('$1.00');
  });

  it('drops a cap that was cleared somewhere else', async () => {
    Object.assign(gateway, { taskCap: 1, dailyCap: 4 });
    await openSpendSettings();
    Object.assign(gateway, { taskCap: null, dailyCap: null });
    await loadConfig();

    await waitFor(() => expect(screen.getByLabelText('Daily cap')).toHaveTextContent('No cap'));
    expect(screen.getByLabelText('Per-task cap')).toHaveTextContent('No cap');
  });

  it('goes back to the saved state when a cap cannot be saved', async () => {
    await openSpendSettings();
    gateway.isDown = true;
    enterCap('Daily cap', '4');

    await waitFor(() =>
      expect(useStore.getState().toasts.map((t) => t.message)).toContain(
        'Could not save limits. Try again',
      ),
    );
    expect(screen.getByLabelText('Daily cap')).toHaveTextContent('No cap');
  });

  it.each([null, 0.125])('sends nothing when you open and leave a cap of %s', async (saved) => {
    gateway.dailyCap = saved;
    await openSpendSettings();
    fireEvent.click(screen.getByLabelText('Daily cap'));
    fireEvent.blur(screen.getByLabelText('Daily cap'));

    expect(screen.queryByRole('alert')).toBeNull();
    expect(gateway.savedLimits).toEqual([]);
  });

  it('shows no caps and accepts no edits when the gateway cannot be reached', async () => {
    gateway.isDown = true;
    await openSpendSettings();

    for (const label of ['Per-task cap', 'Daily cap']) {
      expect(screen.getByLabelText(label)).toHaveTextContent('Not loaded');
      expect(screen.getByLabelText(label)).toBeDisabled();
    }
    expect(screen.getByText("Today's spend: not loaded")).toBeVisible();
  });
});

describe('Live run spend (BB-1349)', () => {
  it.each([
    [null, 'spent $0.00, no per-task cap'],
    [2, 'spent $0.00 of $2.00'],
  ])('compares a task with the per-task cap of %s, not the daily one', async (taskCap, text) => {
    Object.assign(gateway, { taskCap, dailyCap: 9 });
    await loadConfig();
    await startTaskLive('Summarize my inbox', 1);
    render(<RunSurface onBack={vi.fn()} />);

    expect(screen.getByText(text)).toBeVisible();
  });

  it("does not report one task's cost as today's spend when today's spend is unknown", async () => {
    vi.mocked(streamSSE).mockImplementationOnce(async (_path, handlers) => {
      const envelope = { event_type: 'usage.updated', payload: { estimated_cost_usd: 0.03 } };
      handlers.onMessage({ event: 'message', data: JSON.stringify(envelope) });
    });
    await startTaskLive('Summarize my inbox', 1);
    render(<Sidebar />);

    expect(useStore.getState().runSpent).toBe(0.03);
    expect(screen.getByRole('button', { name: "Today's spend: not loaded" })).toBeVisible();
  });
});
