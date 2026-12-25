import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../lib/data/client';
import { useStore } from '../../lib/store/store';
import { deleteConversation, loadTaughtFacts } from './data';

const get = vi.hoisted(() => vi.fn());
const send = vi.hoisted(() => vi.fn());
vi.mock('../../lib/data/client', async (original) => ({
  ...(await original<typeof import('../../lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: get,
  apiSend: send,
}));

const LEFT = { id: 'other', title: 'Another one', ended_at: '2026-10-28' };

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue([LEFT]);
  send.mockReset();
  send.mockResolvedValue({ closed: true });
  useStore.setState({ sessions: [] });
});

it('returns what only this conversation taught', async () => {
  const items = [{ id: 'profile:pref-1', text: 'The user lives in Pune.' }];
  get.mockResolvedValue({ items });
  expect(await loadTaughtFacts('a/b')).toEqual(items);
  expect(get).toHaveBeenCalledWith('/sessions/a%2Fb/facts');
});

describe('deleteConversation', () => {
  it('deletes by the saved id and reloads the list', async () => {
    await deleteConversation('a/b', false);
    expect(send.mock.calls).toEqual([['DELETE', '/sessions/a%2Fb']]);
    expect(useStore.getState().sessions.map((session) => session.id)).toEqual(['other']);
  });

  it('passes on what the gateway says about a deletion that failed', async () => {
    const reason = "The conversation wasn't deleted: database is locked";
    send.mockRejectedValue(new ApiError(reason, 503, 'service_unavailable'));
    await expect(deleteConversation('saved', true)).rejects.toThrow(reason);
    expect(send.mock.calls).toEqual([['DELETE', '/sessions/saved?with_facts=true']]);
  });

  it('does not claim that nothing was deleted when it cannot know', async () => {
    send.mockRejectedValue(new ApiError('Failed to fetch', 0, 'network_error'));
    await expect(deleteConversation('saved', false)).rejects.toThrow(/couldn't confirm/);
  });
});
