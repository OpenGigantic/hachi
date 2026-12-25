// Each answer appears under its own question on the conversation page, whatever happens to the
// page, its connection, and the other pages that show the same conversation.

import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatGateway } from './chat-gateway';

vi.mock('@tanstack/react-router', async (original) => ({
  ...(await original<typeof import('@tanstack/react-router')>()),
  useSearch: () => ({}),
  useNavigate: () => vi.fn(),
}));

let gateway: ChatGateway;

/** Load the page from scratch. The tab's storage stays, as in a reload. */
async function openPage() {
  cleanup();
  vi.resetModules();
  const { useStore } = await import('../src/lib/store/store');
  const { Conversation } = await import('../src/features/conversation/Conversation');
  const { ToastHost } = await import('../src/components/overlays/ToastHost');
  render(
    <>
      <Conversation />
      <ToastHost />
    </>,
  );
  return useStore;
}

type Store = Awaited<ReturnType<typeof openPage>>;

/** Send a message, and return its request once the gateway has it. */
async function send(store: Store, prompt: string) {
  const count = gateway.sent.length;
  act(() => store.getState().startTask(prompt));
  await waitFor(() => expect(gateway.sent).toHaveLength(count + 1));
  const [request] = gateway.sent.slice(-1);
  if (!request) throw new Error('nothing was sent');
  await waitFor(() => expect(gateway.streams(request.sessionId)).toBe(1));
  return request;
}

/** Read the transcript as "Q: question" and "A: answer" lines. */
function transcript(): string[] {
  const rows = document.querySelectorAll('[class*="userMessage"], [class*="hachiMessage"]');
  return [...rows].map((row) => {
    if (row.className.includes('userMessage')) return `Q: ${row.textContent}`;
    return `A: ${row.querySelector('[class*="body"] > div')?.textContent ?? ''}`.trimEnd();
  });
}

const reads = (...lines: string[]) => waitFor(() => expect(transcript()).toEqual(lines));
const isWorking = () => screen.findByRole('button', { name: 'Stop generating' });
const isResting = () => screen.findByRole('button', { name: 'Send message' });

const ask = (id: string, target: string) => ({
  request_id: id,
  operation: 'execute',
  tool: 'run_terminal_command',
  target,
  reason: 'It is not in your allowed commands.',
});

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  gateway = new ChatGateway();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('a turn whose events come after its answer (BB-459)', () => {
  it('leaves no tool call working once the request is answered', async () => {
    const store = await openPage();
    const request = await send(store, 'touch a file');
    gateway.start('live-1', 't1', request);
    gateway.emit('live-1', 't1', 'tool.call.started', { name: 'run_terminal_command' });
    await waitFor(() => expect(screen.getByText('working')).toBeVisible());

    await act(async () => request.answer({ response: 'Done.', turn_id: 't1' }));
    await reads('Q: touch a file', 'A: Done.');
    gateway.emit('live-1', 't1', 'tool.call.completed', { name: 'run_terminal_command' });
    gateway.say('live-1', 't1', 'Done.');
    gateway.end('live-1', 't1');

    await waitFor(() => expect(screen.getByText('done')).toBeVisible());
    await reads('Q: touch a file', 'A: Done.');
  });

  it('does not give the late text of one turn to the next question', async () => {
    const store = await openPage();
    const first = await send(store, 'one');
    gateway.start('live-1', 't1', first);
    await act(async () => first.answer({ response: 'First.', turn_id: 't1' }));
    await isResting();

    const second = await send(store, 'two');
    gateway.say('live-1', 't1', 'First.');
    gateway.end('live-1', 't1');
    gateway.start('live-1', 't2', second);
    gateway.say('live-1', 't2', 'Second.');
    gateway.end('live-1', 't2');

    await reads('Q: one', 'A: First.', 'Q: two', 'A: Second.');
  });
});

describe('a page that is loaded again during an answer (BB-460)', () => {
  it('shows the question, the answer so far, and then the rest', async () => {
    const store = await openPage();
    const request = await send(store, 'write a lot');
    gateway.start('live-1', 't1', request);
    gateway.say('live-1', 't1', 'One ', 'two ');
    await reads('Q: write a lot', 'A: One two');

    await openPage();
    await reads('Q: write a lot', 'A: One two');
    await isWorking();
    gateway.say('live-1', 't1', 'three.');
    gateway.end('live-1', 't1');

    await reads('Q: write a lot', 'A: One two three.');
    await isResting();
  });

  it('keeps the next question below the running answer', async () => {
    gateway.save('live-1', 't0', 'before', 'Saved.');
    gateway.listed = [{ id: 'live-1', title: 'Chat' }];
    sessionStorage.setItem('hachi.liveSessionId', 'live-1');
    gateway.start('live-1', 't1', 'from elsewhere');
    gateway.say('live-1', 't1', 'Slow');
    const store = await openPage();
    await reads('Q: before', 'A: Saved.', 'Q: from elsewhere', 'A: Slow');
    gateway.say('live-1', 't1', ' answer.');
    gateway.end('live-1', 't1');
    await isResting();

    const request = await send(store, 'after');
    gateway.start('live-1', 't2', request);
    gateway.say('live-1', 't2', 'Quick.');
    gateway.end('live-1', 't2');

    await waitFor(() => expect(transcript().at(-1)).toBe('A: Quick.'));
    expect(transcript()).toEqual([
      'Q: before',
      'A: Saved.',
      'Q: from elsewhere',
      'A: Slow answer.',
      'Q: after',
      'A: Quick.',
    ]);
  });

  it('asks again for the approval that the turn waits for', async () => {
    const store = await openPage();
    gateway.start('live-1', 't1', await send(store, 'touch a file'));
    gateway.emit('live-1', 't1', 'permission.requested', ask('r1', 'touch a'));
    await screen.findByRole('button', { name: 'Allow once' });

    await openPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Allow once' }));

    await waitFor(() => expect(gateway.decisions).toEqual(['allow_once r1']));
  });
});

describe('a turn from another tab (BB-461)', () => {
  it('appears as its own question and answer, above a message that waits', async () => {
    const store = await openPage();
    const first = await send(store, 'one');
    gateway.start('live-1', 't1', first);
    gateway.say('live-1', 't1', 'First.');
    gateway.end('live-1', 't1');
    first.answer({ response: 'First.', turn_id: 't1' });
    await isResting();

    const mine = await send(store, 'mine');
    gateway.start('live-1', 't2', 'theirs');
    gateway.say('live-1', 't2', 'For them.');
    gateway.end('live-1', 't2');
    gateway.start('live-1', 't3', mine);
    gateway.say('live-1', 't3', 'For me.');
    gateway.end('live-1', 't3');

    await reads('Q: one', 'A: First.', 'Q: theirs', 'A: For them.', 'Q: mine', 'A: For me.');
  });

  it('appears while nothing was sent from this one', async () => {
    gateway.save('live-1', 't0', 'before', 'Saved.');
    gateway.listed = [{ id: 'live-1', title: 'Chat' }];
    await openPage();
    await reads('Q: before', 'A: Saved.');

    await waitFor(() => expect(gateway.streams('live-1')).toBe(1));
    gateway.start('live-1', 't1', 'from a phone');
    gateway.say('live-1', 't1', 'Hello');
    await isWorking();
    await reads('Q: before', 'A: Saved.', 'Q: from a phone', 'A: Hello');
  });

  it('takes the place of the message that was edited there, and of what followed', async () => {
    gateway.save('live-1', 't0', 'before', 'Saved.');
    gateway.save('live-1', 't1', 'a typo', 'What?');
    gateway.listed = [{ id: 'live-1', title: 'Chat' }];
    await openPage();
    await reads('Q: before', 'A: Saved.', 'Q: a typo', 'A: What?');

    await waitFor(() => expect(gateway.streams('live-1')).toBe(1));
    gateway.emit('live-1', null, 'session.rewound', { turn_id: 't1' });
    gateway.start('live-1', 't2', 'no typo');
    gateway.say('live-1', 't2', 'Yes.');

    await reads('Q: before', 'A: Saved.', 'Q: no typo', 'A: Yes.');
  });
});

describe('switching to another conversation during an answer (BB-462)', () => {
  it('lets the first one finish, and shows it in full afterwards', async () => {
    gateway.save('saved-2', 'old', 'other question', 'Other answer.');
    gateway.listed = [{ id: 'saved-2', title: 'Other' }];
    const store = await openPage();
    act(() => store.getState().newSession());
    const request = await send(store, 'write a lot');
    gateway.start('live-1', 't1', request);
    gateway.say('live-1', 't1', 'One ');
    await reads('Q: write a lot', 'A: One');

    fireEvent.click(screen.getByTitle(/switch conversation/));
    const list = within(screen.getByRole('group', { name: 'Recent sessions' }));
    fireEvent.click(list.getByRole('button', { name: /^Other/ }));
    await reads('Q: other question', 'A: Other answer.');
    gateway.say('live-1', 't1', 'two ');
    await reads('Q: other question', 'A: Other answer.');

    fireEvent.click(screen.getByTitle(/switch conversation/));
    const again = within(screen.getByRole('group', { name: 'Recent sessions' }));
    fireEvent.click(again.getByRole('button', { name: /^write a lot/ }));
    await reads('Q: write a lot', 'A: One two');
    await isWorking();
    gateway.say('live-1', 't1', 'three.');
    gateway.end('live-1', 't1');
    await act(async () => request.answer({ response: 'One two three.', turn_id: 't1' }));

    await reads('Q: write a lot', 'A: One two three.');
    await isResting();
  });
});

describe('a turn that fails (BB-463)', () => {
  it('is sent again from its own question, with the same key', async () => {
    const store = await openPage();
    const first = await send(store, 'one');
    gateway.start('live-1', 't1', first);
    gateway.emit('live-1', 't1', 'session.chat.failed', { error: 'ProviderError: 500' });
    await act(async () =>
      first.answer({ code: 'provider_error', message: 'The model server is busy.' }, 502),
    );
    await reads('Q: one', 'A: The model server is busy.');
    const second = await send(store, 'two');
    gateway.start('live-1', 't2', second);
    gateway.end('live-1', 't2');
    await act(async () => second.answer({ response: 'Second.', turn_id: 't2' }));
    await reads('Q: one', 'A: The model server is busy.', 'Q: two', 'A: Second.');

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(gateway.sent).toHaveLength(3));

    expect(gateway.sent[2]).toMatchObject({ prompt: 'one', key: first.key });
  });

  it('goes on under its question when only the connection broke', async () => {
    const store = await openPage();
    const request = await send(store, 'one');
    gateway.start('live-1', 't1', request);
    gateway.say('live-1', 't1', 'Half ');
    await reads('Q: one', 'A: Half');

    gateway.isDown = true;
    act(() => {
      gateway.dropStreams();
      request.drop();
    });
    await waitFor(() => expect(transcript().at(-1)).toMatch(/^A: Half\s*Cannot reach/));
    gateway.isDown = false;
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(gateway.sent).toHaveLength(2));
    gateway.say('live-1', 't1', 'done.');
    gateway.end('live-1', 't1');

    expect(gateway.sent[1]?.key).toBe(request.key);
    await reads('Q: one', 'A: Half done.');
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });
});

describe('a failed turn after a reload (BB-463)', () => {
  async function failAndReload(prompt: string, requestId: string) {
    gateway.save('saved-1', 't0', 'before', 'Before.');
    sessionStorage.setItem('hachi.liveSessionId', 'saved-1');
    gateway.emit('saved-1', 't1', 'session.chat.started', {
      user_input: prompt,
      request_id: requestId,
    });
    gateway.emit('saved-1', 't1', 'session.chat.failed', { error: 'The server is busy.' });
    await openPage();
  }

  it('is there with its reason, and is sent again with its key', async () => {
    await failAndReload('one', 'k1');
    await reads('Q: before', 'A: Before.', 'Q: one', 'A: The server is busy.');

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => expect(gateway.sent).toHaveLength(1));
    expect(gateway.sent[0]).toMatchObject({ prompt: 'one', key: 'k1' });
  });

  it('offers no retry that would leave out the files of the message', async () => {
    await failAndReload(
      'look\n\n[Attached image: a.png]\n(Use the view_image tool with path: /a)',
      'k1',
    );
    await waitFor(() => expect(screen.getByText('The server is busy.')).toBeVisible());

    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });
});

describe('a session that the gateway no longer has (BB-463)', () => {
  it('is replaced, and the message is sent there once, under the same question', async () => {
    const store = await openPage();
    const first = await send(store, 'one');
    await act(async () => first.answer({ code: 'session_expired', message: 'expired' }, 410));
    await waitFor(() => expect(gateway.sent).toHaveLength(2));
    const second = gateway.sent[1];
    gateway.start('live-2', 't1', second ?? '');
    gateway.end('live-2', 't1');
    await act(async () => second?.answer({ response: 'First.', turn_id: 't1' }));

    await reads('Q: one', 'A: First.');
    expect(second).toMatchObject({ sessionId: 'live-2', prompt: 'one' });
    expect(second?.key).not.toBe(first.key);
    await isResting();
  });

  it('is said at the question when the message may have been handled', async () => {
    const store = await openPage();
    const first = await send(store, 'one');
    await act(async () => first.answer({ code: 'unknown_session', message: 'Unknown' }, 404));

    await reads('Q: one', 'A: Connection reset. Please send your message again.');
    expect(gateway.sent).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(gateway.sent).toHaveLength(2));
    expect(gateway.sent[1]).toMatchObject({ sessionId: 'live-2', prompt: 'one' });
  });
});

describe('approval requests in the chat (BB-464)', () => {
  it('confirms a decision with one message', async () => {
    const store = await openPage();
    gateway.start('live-1', 't1', await send(store, 'touch a file'));
    gateway.emit('live-1', 't1', 'permission.requested', ask('r1', 'touch a'));

    fireEvent.click(await screen.findByRole('button', { name: 'Decline' }));

    await waitFor(() => expect(gateway.decisions).toEqual(['deny r1']));
    expect(store.getState().toasts.map((toast) => toast.message)).toHaveLength(1);
  });

  it('asks for each of two requests, one after the other', async () => {
    const store = await openPage();
    gateway.start('live-1', 't1', await send(store, 'touch two files'));
    gateway.emit('live-1', 't1', 'permission.requested', ask('r1', 'touch a'));
    gateway.emit('live-1', 't1', 'permission.requested', ask('r2', 'touch b'));

    expect(await screen.findByText(/touch a$/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));
    expect(await screen.findByText(/touch b$/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' })); // A double click.
    expect(gateway.decisions).toEqual(['allow_once r1']);

    await waitFor(() => {
      fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));
      expect(gateway.decisions).toEqual(['allow_once r1', 'allow_once r2']);
    });
    expect(screen.queryByRole('button', { name: 'Allow once' })).toBeNull();
  });
});
