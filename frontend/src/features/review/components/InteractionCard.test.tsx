// BB-726: the card showed ids such as "turn:12" for the messages that a turn recalled.

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AgentInteraction } from '../../../lib/data/types';
import { InteractionCard } from './InteractionCard';

vi.mock('../data', () => ({ rateInteraction: vi.fn() }));

const DIGEST = 'journal/0b1c2d3e4f5a6b7c:episode-0b1c2d3e4f5a6b7c';

function interaction(memoryHits: string[]): AgentInteraction {
  return {
    id: '1',
    sessionId: 's',
    turnId: 't',
    ts: '2026-12-24T10:00:00Z',
    tsHuman: 'just now',
    userInput: 'When does the gardener come?',
    agentOutput: 'On Friday.',
    toolCalls: [],
    memoryHits,
    modelUsed: '',
    tokenCost: null,
    tokens: null,
    rating: null,
    notes: null,
  };
}

afterEach(cleanup);

describe('What an answer recalled', () => {
  it('counts past messages and chats, and shows the text of facts', () => {
    render(
      <InteractionCard ix={interaction(['The garden is big.', 'turn:3', 'turn:12', DIGEST])} />,
    );
    expect(screen.getByText('The garden is big.')).toBeDefined();
    expect(screen.getByText('2 earlier messages')).toBeDefined();
    expect(screen.getByText('Summary of 1 earlier chat')).toBeDefined();
    expect(screen.queryByText(/turn:|journal\//)).toBeNull();
  });

  it('leaves a fact alone that only mentions such an id', () => {
    render(<InteractionCard ix={interaction(['The log says turn:3 for a message.'])} />);
    expect(screen.getByText('The log says turn:3 for a message.')).toBeDefined();
    expect(screen.queryByText(/earlier/)).toBeNull();
  });
});
