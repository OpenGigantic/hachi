// The chat's warning that a dollar cap can't stop a model Hachi has no price for.

import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MessageItem } from '../src/features/conversation/components/MessageItem';
import { reconstructMessagesFromEvents, startTaskLive } from '../src/lib/data/domains/chat';
import { streamSSE } from '../src/lib/data/sse';
import type { ChatMessage } from '../src/lib/data/types';
import { useStore } from '../src/lib/store/store';

const MESSAGE =
  "Your daily spending cap can't stop this model, because Hachi has no price for model-x.";

type RuntimeEvent = [eventType: string, payload: Record<string, unknown>];

const TURN: RuntimeEvent[] = [
  ['text.stream.delta', { text: 'Here is ' }],
  ['budget.unenforced', { message: MESSAGE }],
  ['text.stream.delta', { text: 'the answer.' }],
  ['session.chat.completed', {}],
];

vi.mock('../src/lib/data/client', async (original) => ({
  ...(await original<typeof import('../src/lib/data/client')>()),
  USE_MOCKS: false,
  apiGet: vi.fn().mockResolvedValue([]),
  apiSend: vi.fn().mockResolvedValue({ session_id: 's1', response: '' }),
}));

vi.mock('../src/lib/data/sse', () => ({ streamSSE: vi.fn() }));

/** Run one live turn whose stream sends these events, and return Hachi's reply. */
async function replyTo(events: RuntimeEvent[]): Promise<ChatMessage> {
  vi.mocked(streamSSE).mockImplementationOnce(async (_path, handlers) => {
    events.forEach(([eventType, payload], index) => {
      const data = JSON.stringify({ event_type: eventType, payload });
      handlers.onMessage({ id: String(index + 1), event: eventType, data });
    });
    handlers.onClose?.();
  });
  useStore.setState({
    dataMode: 'live',
    streaming: true,
    messages: [
      { id: 1, role: 'you', text: 'hello', cards: [] },
      { id: 2, role: 'hachi', text: '', cards: [] },
    ],
  });
  await startTaskLive('hello', 2);
  return useStore.getState().messages[1];
}

function showReply(msg: ChatMessage) {
  render(<MessageItem msg={msg} isLast isStreaming={false} operator={false} />);
}

beforeEach(() => {
  useStore.setState(useStore.getInitialState(), true);
});

afterEach(cleanup);

describe('a cap that cannot stop the model', () => {
  it('is reported in the chat, and the reply goes on after it', async () => {
    showReply(await replyTo(TURN));

    expect(screen.getByText(MESSAGE)).toBeVisible();
    expect(screen.getByText('notice')).toBeVisible();
    expect(screen.getByText('Here is the answer.')).toBeVisible();
    expect(screen.queryByText('blocked')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    expect(useStore.getState()).toMatchObject({ streaming: false, runDone: true });
  });

  it('keeps one notice for each model when a turn uses two', async () => {
    const second = MESSAGE.replace('model-x', 'model-y');
    showReply(await replyTo([TURN[1], ['budget.unenforced', { message: second }], TURN[3]]));

    expect(screen.getByText(MESSAGE)).toBeVisible();
    expect(screen.getByText(second)).toBeVisible();
  });

  it('is still there after the conversation is loaded again', () => {
    const { messages } = reconstructMessagesFromEvents([
      { event_type: 'session.turn.started', payload: { user_text: 'hello' } },
      ...TURN.map(([event_type, payload]) => ({ event_type, payload })),
    ]);
    showReply(messages[1]);

    expect(screen.getByText(MESSAGE)).toBeVisible();
    expect(screen.getByText('Here is the answer.')).toBeVisible();
  });

  it('shows nothing for an event without a message', async () => {
    const reply = await replyTo([['budget.unenforced', {}], TURN[2], TURN[3]]);
    expect(reply).toMatchObject({ text: 'the answer.', cards: [] });
  });
});
