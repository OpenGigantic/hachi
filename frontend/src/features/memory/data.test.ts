import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/data/client';
import { useStore } from '../../lib/store/store';
import { forgetFact, loadFactSources } from './data';

const get = vi.hoisted(() => vi.fn());
const send = vi.hoisted(() => vi.fn());
vi.mock('../../lib/data/client', async (original) => ({
  ...(await original<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: get,
  apiSend: send,
}));

const FACT = { id: 'core_memory:fact-1/a', text: 'The office is in Pune.', source: 'fact' };
const GROUP = { id: 'core_memory', title: 'The workspace', facts: [FACT] };

beforeEach(() => {
  get.mockReset();
  send.mockReset();
  // The reload after a deletion never ends, so only the deletion changes the list.
  get.mockReturnValue(new Promise(() => {}));
  useStore.setState({ memGroups: [GROUP] });
});

const listed = () => useStore.getState().memGroups.flatMap((group) => group.facts);

it('returns the messages in the order of the gateway', async () => {
  const items = [{ session_id: 's', said_at: '2026-10-28T12:00:00Z', text: 'hi' }];
  get.mockResolvedValue({ items });
  expect(await loadFactSources(FACT.id)).toEqual(items);
  expect(get).toHaveBeenCalledWith('/memory/facts/core_memory%3Afact-1%2Fa/sources');
});

describe('forgetFact', () => {
  it('takes the fact off the list', async () => {
    send.mockResolvedValue({ ok: true, kept_messages: 2 });
    await forgetFact(FACT.id, false);
    expect(send).toHaveBeenCalledWith('DELETE', '/memory/facts/core_memory%3Afact-1%2Fa');
    expect(listed()).toEqual([]);
  });

  it('asks to erase the messages only when told to', async () => {
    send.mockResolvedValue({ ok: true, kept_messages: 0 });
    await forgetFact(FACT.id, true);
    expect(send.mock.lastCall?.[1]).toMatch(/\?erase_messages=true$/);
  });

  it.each([
    [new ApiError('access denied', 403), /Nothing was erased or forgotten/],
    [new ApiError('database is locked', 500), /couldn't confirm/],
  ])('keeps the fact on the list when the gateway answers %s', async (error, message) => {
    send.mockRejectedValue(error);
    await expect(forgetFact(FACT.id, true)).rejects.toThrow(message);
    expect(listed()).toEqual([FACT]);
  });

  it('counts an answer without ok as a failure', async () => {
    send.mockResolvedValue({ ok: false, error: 'memory not available' });
    await expect(forgetFact(FACT.id, false)).rejects.toThrow(/memory not available/);
    expect(listed()).toEqual([FACT]);
  });
});
