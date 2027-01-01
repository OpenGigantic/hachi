import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { applyTurnEvents } from '../../../lib/data/domains/chatTranscript';
import type { ChatMessage } from '../../../lib/data/types';
import { MessageItem } from './MessageItem';
import { formatWorkedDuration } from './TurnActivitySummary';

afterEach(() => {
  cleanup();
});

describe('formatWorkedDuration', () => {
  it('formats sub-second, seconds, and minute durations', () => {
    expect(formatWorkedDuration(400)).toBe('<1s');
    expect(formatWorkedDuration(41_000)).toBe('41s');
    expect(formatWorkedDuration(72_000)).toBe('1m 12s');
    expect(formatWorkedDuration(120_000)).toBe('2m');
  });
});

describe('TurnActivitySummary in MessageItem', () => {
  it('shows "Worked for 41s" and toggles collapsible tool steps with inputs and durations', () => {
    const messages = applyTurnEvents(
      [],
      [
        {
          event_type: 'session.chat.started',
          turn_id: 't1',
          time: '2026-12-31T10:00:00.000Z',
          payload: { user_input: 'Check git status' },
        },
        {
          event_type: 'tool.call.started',
          turn_id: 't1',
          time: '2026-12-31T10:00:02.000Z',
          payload: { name: 'run_terminal_command', input: { command: 'git status' } },
        },
        {
          event_type: 'tool.call.completed',
          turn_id: 't1',
          time: '2026-12-31T10:00:05.500Z',
          payload: { name: 'run_terminal_command', result_preview: 'clean tree' },
        },
        {
          event_type: 'text.stream.delta',
          turn_id: 't1',
          time: '2026-12-31T10:00:40.000Z',
          payload: { text: 'Working tree is clean.' },
        },
        {
          event_type: 'session.chat.completed',
          turn_id: 't1',
          time: '2026-12-31T10:00:41.000Z',
          payload: {},
        },
      ],
    );
    const reply = messages.find((m) => m.role === 'hachi');
    expect(reply).toBeDefined();
    if (!reply) return;

    render(<MessageItem msg={reply} isLast={true} isStreaming={false} operator={false} />);

    const toggle = screen.getByRole('button', { name: /Worked for 41s · 1 step/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('run_terminal_command')).toBeVisible();
    expect(screen.getByText('command=git status')).toBeVisible();
    expect(screen.getByText('3.5s')).toBeVisible();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('command=git status')).toBeNull();
  });

  it('shows live working indicator and active tool name while streaming', () => {
    const reply: ChatMessage = {
      id: 99,
      role: 'hachi',
      text: '',
      cards: [
        {
          key: 'tool-search_skills',
          icon: 'play',
          title: 'search_skills',
          status: 'working',
          cost: 0,
          tool: 'search_skills',
          inputSummary: 'query=deploy',
          startedAt: Date.now() - 3_000,
          expanded: false,
        },
      ],
      replyTurn: {
        id: 't2',
        requestId: 'r2',
        state: 'running',
        earlierText: '',
        text: '',
        finalText: null,
        notice: '',
        isPlaced: true,
        attachmentIds: [],
        startedAt: Date.now() - 5_000,
      },
    };

    render(<MessageItem msg={reply} isLast={true} isStreaming={true} operator={false} />);

    expect(screen.getByRole('button', { name: /Working · .*search_skills/ })).toBeVisible();
    expect(screen.getByText('query=deploy')).toBeVisible();
  });
});
