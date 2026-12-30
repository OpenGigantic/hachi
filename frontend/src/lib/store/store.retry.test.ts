// retryLastMessage through the real send path; only the network is mocked, at src/lib/data.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const net = vi.hoisted(() => ({ apiSend: vi.fn(), streamSSE: vi.fn() }));

vi.mock('../data/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/client')>()),
  USE_MOCKS: false,
  apiSend: net.apiSend,
}));
vi.mock('../data/sse', () => ({ streamSSE: net.streamSSE }));

import type { ChatMessage } from '../data/types';
import { useStore } from './store';

const failedReply: ChatMessage = {
  id: 8,
  role: 'hachi',
  text: 'Something went wrong. Please try again.',
  cards: [],
  error: true,
};

function sentBody(): unknown {
  return net.apiSend.mock.calls.find(([, path]) => String(path).endsWith('/messages'))?.[2];
}

beforeEach(() => {
  net.apiSend
    .mockReset()
    .mockImplementation(async (_method: string, path: string) =>
      path === '/sessions'
        ? { accepted: true, session_id: 'gw-1' }
        : { session_id: 'gw-1', response: 'reply', turn_id: 'bbbb0004' },
    );
  net.streamSSE.mockReset().mockResolvedValue(undefined);
  useStore.setState({ dataMode: 'live', streaming: false });
});

describe('retryLastMessage', () => {
  it('rewinds again when it retries a failed edit', async () => {
    useStore.setState({
      messages: [
        { id: 7, role: 'you', text: 'q2 edited', cards: [], rewindTo: 'aaaa0002' },
        failedReply,
      ],
    });

    useStore.getState().retryLastMessage();

    await vi.waitFor(() =>
      expect(sentBody()).toMatchObject({ prompt: 'q2 edited', rewind_to_turn_id: 'aaaa0002' }),
    );
  });

  it('sends no rewind when it retries an ordinary message', async () => {
    useStore.setState({
      messages: [{ id: 7, role: 'you', text: 'q2', cards: [] }, failedReply],
    });

    useStore.getState().retryLastMessage();

    await vi.waitFor(() => expect(sentBody()).toBeDefined());
    expect(sentBody()).not.toHaveProperty('rewind_to_turn_id', expect.anything());
  });
});
