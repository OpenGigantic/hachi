import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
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
