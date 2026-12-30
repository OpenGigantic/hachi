import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../../../../lib/store/store';
import SpendSection from './SpendSection';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('says which amounts are of one conversation and which of today (BB-451)', async () => {
  const spend = {
    models: [{ model: 'claude-haiku-5-5', cost_usd: 0.018, input_tokens: 900, output_tokens: 90 }],
    session: { cost_usd: 0.018, turns: 2 },
    modalities: { text: 0.018, voice: 0.2 },
    cumulative_usd: 0.37,
  };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(spend))));
  render(<SpendSection />);

  expect(await screen.findByText('Per model (latest conversation)')).toBeTruthy();
  expect(screen.getByText('Latest conversation').parentElement?.textContent).toContain('$0.0180');
  expect(screen.getByText('Today').parentElement?.textContent).toContain('$0.3700');
  expect(screen.queryByText('All time')).toBeNull();
  expect(screen.getByText('Text (latest conversation)').parentElement?.textContent).toContain(
    '$0.0180',
  );
  expect(screen.getByText('voice (today)').parentElement?.textContent).toContain('$0.2000');
});

it("doesn't show today's total as a model when no conversation is open (BB-451)", async () => {
  const spend = { models: [{ model: 'durable-ledger', cost_usd: 0.37 }], cumulative_usd: 0.37 };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(spend))));
  render(<SpendSection />);

  expect(await screen.findByText('Today')).toBeTruthy();
  expect(screen.queryByText('durable-ledger')).toBeNull();
  expect(screen.queryByText(/Per model/)).toBeNull();
});

describe('SpendSection caps in force (BB-630)', () => {
  const noCaps = {
    max_daily_cost_usd: null,
    max_session_cost_usd: null,
    max_session_tokens: null,
    max_turn_cost_usd: null,
    max_turn_tokens: null,
  };

  function show(caps: Record<string, number>, more: object = {}) {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}')));
    useStore.getState().hydrate({
      spent: 1,
      taskCap: caps.max_turn_cost_usd ?? null,
      dailyCap: caps.max_daily_cost_usd ?? null,
      dailySpend: {
        spent_usd: 1,
        daily_cap_usd: caps.max_daily_cost_usd ?? null,
        task_cap_usd: caps.max_turn_cost_usd ?? null,
        date: '2026-12-24',
        caps: { ...noCaps, ...caps },
        cap_variables: {},
        caps_notice: null,
        ...more,
      },
    });
    render(<SpendSection />);
  }

  it('names the variable behind a cap and offers no way to remove it', () => {
    show(
      { max_daily_cost_usd: 5, max_turn_cost_usd: 2 },
      { cap_variables: { max_daily_cost_usd: 'HACHI_MAX_DAILY_COST_USD' } },
    );

    expect(screen.getByText(/environment variable HACHI_MAX_DAILY_COST_USD/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Remove daily cap' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Remove per-task cap' })).toBeTruthy();
  });

  it('shows the caps that the page cannot change', () => {
    show(
      { max_session_cost_usd: 3, max_turn_tokens: 9000 },
      { cap_variables: { max_turn_tokens: 'HACHI_MAX_TURN_TOKENS' } },
    );

    expect(
      screen.getByText(
        'Also in force: $3 per conversation, 9000 tokens per task (from HACHI_MAX_TURN_TOKENS).',
      ),
    ).toBeTruthy();
  });

  it('says that an open conversation keeps its caps, and what is wrong with a variable', () => {
    show({}, { caps_notice: 'HACHI_MAX_DAILY_COST_USD must be a finite number.' });

    expect(screen.getByText(/An open one keeps the caps that it started with/)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('HACHI_MAX_DAILY_COST_USD');
    expect(screen.queryByText(/Also in force/)).toBeNull();
  });
});
