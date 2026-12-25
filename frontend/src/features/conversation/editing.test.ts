import { describe, expect, it } from 'vitest';
import type { ChatMessage } from '../../lib/data/types';
import { canEditMessage } from './editing';

const sent: ChatMessage = {
  id: 1,
  role: 'you',
  text: 'Find refurbished laptops',
  cards: [],
  turn: { sessionId: 'gw-1', turnId: '0123abcd' },
};

const live = { liveSessionId: 'gw-1', streaming: false, isPastSession: false };

describe('canEditMessage', () => {
  it('allows editing a message this conversation sent', () => {
    expect(canEditMessage(sent, live)).toBe(true);
  });

  it.each([
    ['a reply', { ...sent, role: 'hachi' as const }, live],
    ['a message with no turn', { ...sent, turn: undefined }, live],
    ['a message from another session', sent, { ...live, liveSessionId: 'gw-2' }],
    ['a message while Hachi is replying', sent, { ...live, streaming: true }],
    ['a message in a past conversation', sent, { ...live, isPastSession: true }],
    [
      'a message with attachments',
      { ...sent, attachments: [{ name: 'specs.pdf', mediaType: 'application/pdf', size: 1 }] },
      live,
    ],
  ])('refuses %s', (_label, message, view) => {
    expect(canEditMessage(message, view)).toBe(false);
  });
});
