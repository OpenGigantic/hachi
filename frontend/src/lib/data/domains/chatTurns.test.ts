import { beforeEach, describe, expect, it } from 'vitest';
import { useStore } from '../../store/store';
import type { ChatMessage } from '../types';
import { bindTurn, keepTurns } from './chatTurns';

function you(id: number, text: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id, role: 'you', text, cards: [], ...extra };
}

function hachi(id: number, text = ''): ChatMessage {
  return { id, role: 'hachi', text, cards: [] };
}

beforeEach(() => {
  useStore.setState({ messages: [] });
});

describe('bindTurn', () => {
  it('records the turn on the message that started it', () => {
    useStore.setState({ messages: [you(1, 'q1'), hachi(2, 'a1'), you(3, 'q2'), hachi(4)] });

    bindTurn(4, 'q2', 'gw-1', '0123abcd');

    const [q1, , q2] = useStore.getState().messages;
    expect(q2.turn).toEqual({ sessionId: 'gw-1', turnId: '0123abcd' });
    expect(q1.turn).toBeUndefined();
  });

  it('forgets the turn an edit replaced once the edit has its own turn', () => {
    useStore.setState({ messages: [you(3, 'q2 edited', { rewindTo: 'aaaa0002' }), hachi(4)] });

    bindTurn(4, 'q2 edited', 'gw-1', '0123abcd');

    expect(useStore.getState().messages[0].rewindTo).toBeUndefined();
  });

  it('finds the message by its text when a history reload replaced the reply', () => {
    useStore.setState({ messages: [you(31, 'q1'), hachi(32, 'a1')] });

    bindTurn(2, 'q1', 'gw-1', '0123abcd');

    expect(useStore.getState().messages[0].turn).toEqual({ sessionId: 'gw-1', turnId: '0123abcd' });
  });

  it.each([
    ['without a turn id', [you(1, 'q1'), hachi(2)], 2, 'q1', undefined],
    [
      'when the reply is gone and you sent something else since',
      [you(5, 'q2'), hachi(6)],
      2,
      'q1',
      '0123abcd',
    ],
    [
      'when the last message you sent already has a turn',
      [you(5, 'q1', { turn: { sessionId: 'gw-1', turnId: 'ffff0000' } }), hachi(6)],
      2,
      'q1',
      '0123abcd',
    ],
  ])('changes nothing %s', (_label, messages, hachiId, sent, turnId) => {
    useStore.setState({ messages });

    bindTurn(hachiId, sent, 'gw-1', turnId);

    expect(useStore.getState().messages).toBe(messages);
  });
});

describe('keepTurns', () => {
  const turn1 = { sessionId: 'gw-1', turnId: 'aaaa0001' };
  const turn2 = { sessionId: 'gw-1', turnId: 'aaaa0002' };

  it('carries turns onto a reloaded copy of the same conversation', () => {
    useStore.setState({
      messages: [
        you(1, 'q1', { turn: turn1 }),
        hachi(2, 'a1'),
        you(3, 'q2', { turn: turn2 }),
        hachi(4, 'a2'),
      ],
    });

    const kept = keepTurns([you(91, 'q1'), hachi(92, 'a1'), you(93, 'q2'), hachi(94, 'a2')]);

    expect(kept.map((m) => m.turn)).toEqual([turn1, undefined, turn2, undefined]);
  });

  it('carries nothing when the reloaded conversation differs from the one on screen', () => {
    useStore.setState({
      // "q1" failed to send, so the transcript never got it.
      messages: [you(1, 'q1'), hachi(2, 'failed'), you(3, 'yes', { turn: turn1 }), hachi(4, 'a')],
    });
    const reloaded = [you(91, 'yes'), hachi(92, 'a')];

    expect(keepTurns(reloaded)).toBe(reloaded);
  });
});
