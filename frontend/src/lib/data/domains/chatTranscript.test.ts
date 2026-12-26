import { describe, expect, it } from 'vitest';

import type { ChatMessage } from '../types';
import {
  answerTurn,
  applyTurnEvents,
  awaitTurn,
  failTurn,
  isWorking,
  loseTurns,
  replayHistory,
  resendTurn,
  stopTurns,
  type TurnEvent,
} from './chatTranscript';

/** Send a message from this tab under the key "key-<id>", where the id is that of the reply. */
function sendMessage(messages: ChatMessage[], id: number, text: string): ChatMessage[] {
  const pair: ChatMessage[] = [
    { id: id - 1, role: 'you', text, cards: [] },
    { id, role: 'hachi', text: '', cards: [] },
  ];
  return awaitTurn([...messages, ...pair], id, `key-${id}`, []);
}

const event = (turn: string | null, type: string, payload: object = {}): TurnEvent => ({
  event_type: type,
  payload: { ...payload },
  turn_id: turn,
});
const start = (turn: string, requestId: string | null, input = 'from elsewhere') =>
  event(turn, 'session.chat.started', { request_id: requestId, user_input: input });
const say = (turn: string | null, text: string) => event(turn, 'text.stream.delta', { text });
const tool = (turn: string, step: 'started' | 'completed', name = 'search') =>
  event(turn, `tool.call.${step}`, { name, result_preview: step === 'completed' ? 'found' : '' });
const end = (turn: string | null, notice?: string) =>
  event(turn, 'session.chat.completed', { notice });
const fail = (turn: string, error: string) => event(turn, 'session.chat.failed', { error });
const save = (turn: string | null, question: string, answer: string) => [
  event(turn, 'session.turn.started', { user_text: question }),
  say(turn, answer),
  end(turn),
];

const read = (messages: ChatMessage[]) =>
  messages.map(({ role, text }) => `${role === 'you' ? 'Q' : 'A'}: ${text}`);

describe('the message that an event belongs to', () => {
  it('is the one sent with the key that its turn started with', () => {
    let messages = sendMessage([], 2, 'one');
    messages = sendMessage(messages, 4, 'two');
    messages = applyTurnEvents(messages, [
      start('t2', 'key-4'),
      start('t1', 'key-2'),
      say('t1', 'First.'),
      say('t2', 'Second.'),
      end('t1'),
    ]);

    expect(messages.find((m) => m.id === 2)?.text).toBe('First.');
    expect(messages.find((m) => m.id === 4)?.text).toBe('Second.');
    expect(messages.filter(isWorking).map((m) => m.id)).toEqual([4]);
  });

  it('is a new one, with its question, for a turn from elsewhere', () => {
    const question = 'look\n\n[Attached image: a.png]\n(Use the view_image tool with path: /a)';
    const mine = sendMessage([], 2, 'mine');
    const messages = applyTurnEvents(mine, [
      start('t1', 'key-of-another-tab', question),
      say('t1', 'Theirs.'),
      end('t1'),
      start('t2', 'key-2'),
      say('t2', 'Mine.'),
    ]);

    expect(read(messages)).toEqual(['Q: look', 'A: Theirs.', 'Q: mine', 'A: Mine.']);
    expect(messages[0]?.attachments?.map((file) => file.name)).toEqual(['a.png']);
  });

  it('is the oldest unfinished one when the event names no turn', () => {
    let messages = stopTurns(sendMessage([], 2, 'one'));
    messages = sendMessage(messages, 4, 'two');
    messages = applyTurnEvents(messages, [say(null, 'late'), end(null, 'Stopped.')]);
    messages = applyTurnEvents(messages, [say(null, 'Done.'), end(null)]);

    expect(read(messages)).toEqual(['Q: one', 'A: late\n\nStopped.', 'Q: two', 'A: Done.']);
  });

  it('shows an answer without its question when the log has lost the start', () => {
    expect(read(applyTurnEvents([], [say('t1', 'rest')]))).toEqual(['A: rest']);
  });

  it('leaves the other messages the same objects', () => {
    const before = applyTurnEvents(sendMessage([], 2, 'one'), [...save('t0', 'q', 'a')]);
    const after = applyTurnEvents(before, [start('t1', 'key-2'), say('t1', 'x')]);

    expect(after.slice(0, 3)).toEqual(before.slice(0, 3));
    expect(after.slice(0, 3).every((message, index) => message === before[index])).toBe(true);
    expect(after[3]).not.toBe(before[3]);
    expect(before[3]?.text).toBe('');
  });
});

describe('a conversation that another tab rewinds', () => {
  const rewind = (turn: string) => event(null, 'session.rewound', { turn_id: turn });
  const three = replayHistory(
    [],
    [...save('t1', 'one', '1'), ...save('t2', 'two', '2'), ...save('t3', 'three', '3')],
  );

  it('loses the turn and what follows it, and then shows the edited message', () => {
    const messages = applyTurnEvents(three, [
      rewind('t2'),
      start('t4', 'key-of-another-tab', 'two, edited'),
      say('t4', 'New.'),
    ]);

    expect(read(messages)).toEqual(['Q: one', 'A: 1', 'Q: two, edited', 'A: New.']);
  });

  it('stays as it is when the turn is gone already, as in the tab that sent the edit', () => {
    const edited = sendMessage(three.slice(0, 2), 100, 'two, edited');

    const messages = applyTurnEvents(edited, [rewind('t2'), start('t4', 'key-100')]);

    expect(read(messages)).toEqual(['Q: one', 'A: 1', 'Q: two, edited', 'A: ']);
  });
});

describe('the answer to the request', () => {
  const running = applyTurnEvents(sendMessage([], 2, 'one'), [
    start('t1', 'key-2'),
    say('t1', 'Let me look.'),
    tool('t1', 'started'),
    say('t1', 'It'),
  ]);

  it('is the final text after what Hachi said before its last tool call', () => {
    let messages = answerTurn(running, 'key-2', { turn_id: 't1', response: 'It is here.' });
    expect(messages[1]?.text).toBe('Let me look.\n\nIt is here.');
    expect(messages[1]?.cards[0]?.status).toBe('done');

    messages = applyTurnEvents(messages, [say('t1', ' is here.'), end('t1')]);
    expect(messages[1]?.text).toBe('Let me look.\n\nIt is here.');
  });

  it('still lets late events bring a tool call with the text before it', () => {
    let messages = answerTurn(sendMessage([], 2, 'one'), 'key-2', {
      turn_id: 't1',
      response: 'Done.',
    });
    messages = applyTurnEvents(messages, [
      start('t1', 'key-2'),
      say('t1', 'Let me look.'),
      tool('t1', 'started'),
      tool('t1', 'completed'),
      say('t1', 'Done.'),
      end('t1'),
    ]);

    expect(messages[1]?.text).toBe('Let me look.\n\nDone.');
    expect(messages[1]?.cards).toMatchObject([{ status: 'done', detail: 'found' }]);
  });

  it('keeps the streamed text when it says why the turn stopped early', () => {
    const messages = answerTurn(running, 'key-2', { response: '[MARKER]', notice: 'Too long.' });

    expect(messages[1]?.text).toBe('Let me look.\n\nIt\n\nToo long.');
    expect(messages[1]?.cards[0]?.status).toBe('stopped');
  });

  it('takes the place of the same turn from the history, which names no key', () => {
    let messages = sendMessage([], 2, 'one');
    messages = applyTurnEvents(messages, save('t1', 'one', 'First.'));
    expect(messages).toHaveLength(4);
    messages = answerTurn(messages, 'key-2', { turn_id: 't1', response: 'First.' });

    expect(read(messages)).toEqual(['Q: one', 'A: First.']);
    expect(messages[1]?.id).toBe(2);
  });

  it('changes nothing in another conversation', () => {
    const other = applyTurnEvents([], save('t1', 'other', 'Other.'));

    expect(answerTurn(other, 'key-2', { turn_id: 't1', response: 'First.' })).toBe(other);
  });
});

describe('a turn that fails', () => {
  const running = applyTurnEvents(sendMessage([], 2, 'one'), [
    start('t1', 'key-2'),
    say('t1', 'Half'),
    tool('t1', 'started'),
  ]);

  it('says once why, in the words of the answer to the request', () => {
    const byEvent = applyTurnEvents(running, [fail('t1', 'HTTPStatusError')]);
    const messages = failTurn(byEvent, 'key-2', 'The server is busy.', false);

    expect(messages[1]).toMatchObject({ text: 'Half\n\nThe server is busy.', error: true });
    expect(messages[1]?.cards[0]?.status).toBe('stopped');
  });

  it('keeps those words when its events come later', () => {
    let messages = failTurn(sendMessage([], 2, 'one'), 'key-2', 'The server is busy.', false);
    messages = applyTurnEvents(messages, [start('t1', 'key-2'), fail('t1', 'HTTPStatusError')]);

    expect(messages[1]).toMatchObject({ text: 'The server is busy.', error: true });
  });

  it('starts again under the same question when it is sent again', () => {
    let messages = failTurn(running, 'key-2', 'The server is busy.', false);
    messages = applyTurnEvents(messages, save('t2', 'later', 'Later.'));
    messages = awaitTurn(messages, 2, 'key-2', []);
    expect(read(messages)).toEqual(['Q: later', 'A: Later.', 'Q: one', 'A: ']);

    messages = applyTurnEvents(messages, [start('t3', 'key-2'), say('t3', 'Whole.'), end('t3')]);
    expect(read(messages).slice(2)).toEqual(['Q: one', 'A: Whole.']);
    expect(messages[3]).toMatchObject({ error: false, cards: [] });
  });

  it('goes on where it was when only the connection broke', () => {
    let messages = loseTurns(running, 'No connection.', new Set());
    expect(messages[1]).toMatchObject({ text: 'Half\n\nNo connection.', error: true });
    expect(loseTurns(running, 'No connection.', new Set(['key-2']))).toEqual(running);

    messages = applyTurnEvents(messages, [say('t1', 'Rest'), end('t1')]);
    expect(messages[1]).toMatchObject({ text: 'Half\n\nRest', error: false });
  });

  it('says why its message is sent again under another key', () => {
    let messages = resendTurn(running, 'key-2', 'key-2-r', 'The session is new.');
    expect(messages[1]?.text).toBe('The session is new.');
    messages = answerTurn(messages, 'key-2-r', { turn_id: 't2', response: 'Whole.' });

    expect(read(messages)).toEqual(['Q: one', 'A: Whole.']);
  });
});

describe('the history of a conversation', () => {
  it('goes before a message that was sent while it loaded, and starts its turn', () => {
    const messages = replayHistory(sendMessage([], 2, 'new'), [
      ...save('t1', 'old', 'Old.'),
      start('t2', 'key-2'),
      say('t2', 'Ne'),
    ]);

    expect(read(messages)).toEqual(['Q: old', 'A: Old.', 'Q: new', 'A: Ne']);
    expect(messages.filter(isWorking)).toHaveLength(1);
  });

  it('gives no saved text to a waiting message when it names no turns', () => {
    const messages = replayHistory(sendMessage([], 2, 'new'), save(null, 'old', 'Old.'));

    expect(read(messages)).toEqual(['Q: old', 'A: Old.', 'Q: new', 'A: ']);
  });

  it('replaces finished messages that nothing can match when it names no turns', () => {
    const finished = applyTurnEvents(sendMessage([], 2, 'one'), [say(null, 'First.'), end(null)]);

    expect(read(replayHistory(finished, save(null, 'one', 'First.')))).toEqual([
      'Q: one',
      'A: First.',
    ]);
  });

  it('does not repeat the text of a turn that is here already', () => {
    const live = applyTurnEvents([], [start('t1', null, 'one'), say('t1', 'First.'), end('t1')]);

    expect(read(applyTurnEvents(live, save('t1', 'one', 'First.')))).toEqual([
      'Q: one',
      'A: First.',
    ]);
  });

  it('shows the tools of an answer, and keeps the details of cards that are here already', () => {
    const [question, ...answer] = save('t1', 'one', 'First.');
    const used = event('t1', 'tool.call.completed', { name: 'search', result_preview: '' });
    const saved = [question, used, ...answer];
    const live = applyTurnEvents(
      [],
      [start('t1', null, 'one'), tool('t1', 'completed'), say('t1', 'First.'), end('t1')],
    );

    const shown = [replayHistory([], saved), applyTurnEvents(live, saved)].map((messages) =>
      messages.flatMap(({ cards }) => cards.map((card) => [card.title, card.status, card.detail])),
    );

    expect(shown).toEqual([[['search', 'done', '']], [['search', 'done', 'found']]]);
  });
});
