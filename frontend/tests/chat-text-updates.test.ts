// What a piece of streamed text costs the page: one update of the store.

import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { startTaskLive } from '../src/lib/data/domains/chat';
import { useStore } from '../src/lib/store/store';
import { ChatGateway } from './chat-gateway';

let gateway: ChatGateway;

const reply = () => useStore.getState().messages.at(-1)?.text;
const runText = () => useStore.getState().runLines.at(-1)?.text;

/** Send a message whose answer has started with "One ". */
async function startAnswer() {
  void startTaskLive('count', 2);
  await vi.waitFor(() => expect(gateway.sent).toHaveLength(1));
  const [request] = gateway.sent;
  if (!request) throw new Error('nothing was sent');
  await vi.waitFor(() => expect(gateway.streams(request.sessionId)).toBe(1));
  gateway.start('live-1', 't1', request);
  gateway.say('live-1', 't1', 'One ');
  await vi.waitFor(() => expect(reply()).toBe('One '));
}

beforeEach(async () => {
  sessionStorage.clear();
  gateway = new ChatGateway();
  useStore.setState({
    dataMode: 'live',
    messages: [
      { id: 1, role: 'you', text: 'count', cards: [] },
      { id: 2, role: 'hachi', text: '', cards: [] },
    ],
  });
});
afterEach(() => {
  useStore.getState().newSession();
  vi.unstubAllGlobals();
});

it('shows a piece of text in the chat and on the run screen with one update', async () => {
  await startAnswer();
  const shown: [string | undefined, string | undefined][] = [];
  const stop = useStore.subscribe(() => shown.push([reply(), runText()]));

  gateway.say('live-1', 't1', 'two ');
  await vi.waitFor(() => expect(runText()).toBe('One two '));
  gateway.say('live-1', 't1', 'three.');
  await vi.waitFor(() => expect(runText()).toBe('One two three.'));
  stop();

  expect(shown).toEqual([
    ['One two ', 'One two '],
    ['One two three.', 'One two three.'],
  ]);
});

it('starts a new line on the run screen for the text after a tool call', async () => {
  await startAnswer();

  gateway.emit('live-1', 't1', 'tool.call.started', { name: 'search' });
  gateway.emit('live-1', 't1', 'tool.call.completed', { name: 'search' });
  gateway.say('live-1', 't1', 'Found.');
  await vi.waitFor(() => expect(runText()).toBe('Found.'));

  expect(useStore.getState().runLines.map((line) => line.text)).toEqual([
    'hachi ▸ working on your task',
    'One ',
    '▸ search',
    '✓ search',
    'Found.',
  ]);
});

it('writes nothing to the storage of the browser while text arrives', async () => {
  await startAnswer();
  const write = vi.spyOn(localStorage, 'setItem');

  gateway.say('live-1', 't1', 'two ');
  await vi.waitFor(() => expect(runText()).toBe('One two '));

  expect(write).not.toHaveBeenCalled();
  write.mockRestore();
});

it('still keeps the theme and the operator view for the next visit', () => {
  const saved = () => JSON.parse(localStorage.getItem('hachi-store') ?? '{}').state;

  useStore.getState().setTheme('dark');
  expect(saved()).toMatchObject({ theme: 'dark', operator: false });
  useStore.getState().setOperator(true);
  expect(saved()).toMatchObject({ theme: 'dark', operator: true });
  useStore.getState().setTheme('auto');
  useStore.getState().setOperator(false);
  expect(saved()).toMatchObject({ theme: 'auto', operator: false });
});
