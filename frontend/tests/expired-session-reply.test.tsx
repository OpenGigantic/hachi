// After a gateway restart the first send can answer 410. The app opens a new session,
// sends the prompt again, and has to show the reply in place of the reset notice.

import { act, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';

import { Conversation } from '../src/features/conversation/Conversation';
import { startTaskLive } from '../src/lib/data/domains/chat';
import { useStore } from '../src/lib/store/store';

const gateway = vi.hoisted(() => ({ sends: 0, answer: () => {} }));

vi.mock('../src/lib/data/client', async (original) => {
  const client = await original<typeof import('../src/lib/data/client')>();
  return {
    ...client,
    USE_MOCKS: false,
    apiGet: vi.fn(async (path: string) => {
      if (path === '/sessions') return [];
      return path === '/voice/config' ? { configured: false } : {};
    }),
    apiSend: vi.fn(async (_method: string, path: string) => {
      if (!path.endsWith('/messages')) return { session_id: 'live' };
      gateway.sends += 1;
      if (gateway.sends === 1) {
        throw new client.ApiError('The session expired.', 410, 'session_expired');
      }
      await new Promise<void>((resolve) => {
        gateway.answer = resolve;
      });
      return { session_id: 'saved', response: 'Here is the answer.' };
    }),
  };
});

vi.mock('../src/lib/data/sse', () => ({ streamSSE: vi.fn(async () => {}) }));

vi.mock('@tanstack/react-router', async (original) => ({
  ...(await original<typeof import('@tanstack/react-router')>()),
  useSearch: () => ({}),
  useNavigate: () => vi.fn(),
}));

it('shows the reply that arrives after an expired session is replaced', async () => {
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  useStore.setState({
    dataMode: 'live',
    inContext: null,
    streaming: true,
    messages: [
      { id: 1, role: 'you', text: 'hello', cards: [] },
      { id: 2, role: 'hachi', text: '', cards: [] },
    ],
  });
  render(<Conversation />);

  const turn = startTaskLive('hello', 2);
  // The model takes a while, so the notice is on screen before the reply arrives.
  expect(await screen.findAllByText(/Please send your message again/)).not.toHaveLength(0);
  await act(async () => {
    gateway.answer();
    await turn;
  });

  expect(gateway.sends).toBe(2);
  expect(useStore.getState().messages.at(-1)?.text).toBe('Here is the answer.');
  expect(screen.queryAllByText(/Please send your message again/)).toHaveLength(0);
  expect(screen.queryAllByText('Here is the answer.')).not.toHaveLength(0);
  expect(screen.queryByRole('button', { name: /retry/i })).toBeNull();
});
