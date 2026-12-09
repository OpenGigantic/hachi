// Tests for the tool calls the operator loader derives from GET /runtime/events.

import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiGetMock = vi.fn();
vi.mock('../client', () => ({
  USE_MOCKS: false,
  apiGet: (path: string, params?: unknown) => apiGetMock(path, params),
  registerReconnectCallback: vi.fn(),
}));

import { loadOperator } from './operator';
import { useStore } from '../../store/store';
import { EMPTY_VALUE } from '../../ui/format';

let sequence = 0;

function toolEvent(
  name: 'tool.call.started' | 'tool.call.completed',
  tool: string,
  timestamp: string,
  extra: Record<string, unknown> = {},
) {
  sequence += 1;
  return { name, payload: { name: tool, ...extra }, timestamp, sequence };
}

async function toolCallsFor(events: unknown[]) {
  apiGetMock.mockImplementation((path: string) =>
    Promise.resolve(path === '/runtime/events' ? events : []),
  );
  await loadOperator();
  return useStore.getState().toolCalls.map(({ tool, inp, out, dur }) => ({ tool, inp, out, dur }));
}

beforeEach(() => {
  apiGetMock.mockReset();
  useStore.getState().hydrate({ toolCalls: [] });
});

describe('loadOperator tool calls (BB-183)', () => {
  it('pairs each call to a tool with its own completion', async () => {
    const calls = await toolCallsFor([
      toolEvent('tool.call.started', 'grep', '2026-12-08T10:00:00Z', { input: 'a' }),
      toolEvent('tool.call.completed', 'grep', '2026-12-08T10:00:00.100Z', {
        result_preview: 'first',
      }),
      toolEvent('tool.call.started', 'grep', '2026-12-08T10:00:01Z', { input: 'b' }),
      toolEvent('tool.call.completed', 'grep', '2026-12-08T10:00:01.300Z', {
        result_preview: 'second',
      }),
    ]);
    expect(calls).toEqual([
      { tool: 'grep', inp: 'a', out: 'first', dur: '100ms' },
      { tool: 'grep', inp: 'b', out: 'second', dur: '300ms' },
    ]);
  });

  it('completes overlapping calls to a tool in start order', async () => {
    const calls = await toolCallsFor([
      toolEvent('tool.call.started', 'grep', '2026-12-08T10:00:00Z', { input: 'a' }),
      toolEvent('tool.call.started', 'grep', '2026-12-08T10:00:00.200Z', { input: 'b' }),
      toolEvent('tool.call.completed', 'grep', '2026-12-08T10:00:00.500Z', {
        result_preview: 'first',
      }),
    ]);
    expect(calls).toEqual([
      { tool: 'grep', inp: 'a', out: 'first', dur: '500ms' },
      { tool: 'grep', inp: 'b', out: EMPTY_VALUE, dur: EMPTY_VALUE },
    ]);
  });

  it('ignores a completion that has no start', async () => {
    const calls = await toolCallsFor([
      toolEvent('tool.call.completed', 'grep', '2026-12-08T10:00:00Z', {
        result_preview: 'orphan',
      }),
      toolEvent('tool.call.started', 'grep', '2026-12-08T10:00:01Z', { input: 'a' }),
    ]);
    expect(calls).toEqual([{ tool: 'grep', inp: 'a', out: EMPTY_VALUE, dur: EMPTY_VALUE }]);
  });
});
