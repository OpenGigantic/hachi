import { describe, expect, it } from 'vitest';
import { ApiError } from '../client';
import type { ChatMessage } from '../types';
import { buildTurnKey, extractInjectedAttachments, reconstructMessagesFromEvents } from './chat';
import {
  promptFailureMessage,
  promptFailureState,
  retriedPromptMessages,
  sessionResetState,
} from './chat_recovery';

describe('reconstructMessagesFromEvents', () => {
  it('reconstructs text and tool state in event order', () => {
    const result = reconstructMessagesFromEvents([
      { sequence: 1, event_type: 'session.turn.started', payload: { user_text: 'hello' } },
      { sequence: 2, event_type: 'text.stream.delta', payload: { text: 'world' } },
      { sequence: 3, event_type: 'tool.call.started', payload: { name: 'search' } },
      {
        sequence: 4,
        event_type: 'tool.call.completed',
        payload: { name: 'search', result_preview: 'found it' },
      },
      { sequence: 5, event_type: 'session.chat.completed', payload: {} },
    ]);

    expect(result.lastSeq).toBe(5);
    expect(result.messages).toHaveLength(2);
    expect(result.messages[0].text).toBe('hello');
    expect(result.messages[1].text).toBe('world');
    expect(result.messages[1].cards[0]).toMatchObject({
      key: 'tool-search',
      status: 'done',
      detail: 'found it',
    });
  });

  it('replays 10,000 turns without quadratic message scans', () => {
    const events: Array<{
      sequence: number;
      event_type: string;
      payload: Record<string, unknown>;
    }> = [];
    let sequence = 0;
    for (let turn = 0; turn < 10_000; turn += 1) {
      events.push({
        sequence: ++sequence,
        event_type: 'session.turn.started',
        payload: { user_text: `turn ${turn}` },
      });
      for (let delta = 0; delta < 10; delta += 1) {
        events.push({
          sequence: ++sequence,
          event_type: 'text.stream.delta',
          payload: { text: 'x' },
        });
      }
      events.push({ sequence: ++sequence, event_type: 'session.chat.completed', payload: {} });
    }

    const started = performance.now();
    const result = reconstructMessagesFromEvents(events);
    const elapsedMs = performance.now() - started;

    expect(result.messages).toHaveLength(20_000);
    expect(result.messages.at(-1)?.text).toBe('xxxxxxxxxx');
    expect(elapsedMs).toBeLessThan(800);
  });
});

describe('extractInjectedAttachments: strip tool-protocol injection (BB-84)', () => {
  const SAMPLE =
    'explain the image\n\n[Attached image: hachi logo.png]\n(Use the view_image tool with path: C:\\Users\\foo\\blobs\\f89b)';

  it('strips injection block and returns name', () => {
    const result = extractInjectedAttachments(SAMPLE);
    expect(result.text).toBe('explain the image');
    expect(result.attachments).toEqual([{ name: 'hachi logo.png' }]);
  });

  it('passes through text with no injection unchanged', () => {
    const result = extractInjectedAttachments('just a normal message');
    expect(result.text).toBe('just a normal message');
    expect(result.attachments).toHaveLength(0);
  });

  it('extracts two attachments from one message', () => {
    const two =
      'caption\n\n[Attached image: a.png]\n(Use the view_image tool with path: /tmp/a)' +
      '\n\n[Attached file: b.pdf]\n(Use the read_file tool with path: /tmp/b)';
    const result = extractInjectedAttachments(two);
    expect(result.text).toBe('caption');
    expect(result.attachments).toEqual([{ name: 'a.png' }, { name: 'b.pdf' }]);
  });
});

describe('promptFailureMessage', () => {
  it('explains how to authenticate after a 401', () => {
    const message = promptFailureMessage(new ApiError('unauthorized', 401, 'unauthorized'));
    expect(message).toContain('hachi serve --open');
    expect(message).toContain('Authentication failed');
  });

  it('keeps the provider message when the provider rejects the key', () => {
    const message = promptFailureMessage(
      new ApiError('Invalid API key for this endpoint', 401, 'provider_error'),
    );
    expect(message).toBe('Invalid API key for this endpoint');
    expect(message).not.toContain('hachi serve --open');
  });

  it('names the gateway when the connection is down', () => {
    const message = promptFailureMessage(new ApiError('network_error', 0, 'network_error'));
    expect(message).toContain('Cannot reach the gateway');
  });

  it('keeps an actionable gateway message', () => {
    expect(
      promptFailureMessage(
        new ApiError('No LLM provider is configured', 503, 'provider_unavailable'),
      ),
    ).toBe('No LLM provider is configured');
  });

  it('marks the empty assistant bubble as an error', () => {
    const messages: ChatMessage[] = [
      { id: 1, role: 'you', text: 'hi', cards: [] },
      { id: 2, role: 'hachi', text: '', cards: [] },
    ];
    const state = promptFailureState(
      messages,
      2,
      new ApiError('unauthorized', 401, 'unauthorized'),
    );
    expect(state.reconnecting).toBe(false);
    expect(state.messages[1]).toMatchObject({ text: state.message, error: true });
  });

  it('clears active sessions and fills the bubble after a lost session', () => {
    const state = sessionResetState(
      [{ id: 2, role: 'hachi', text: '', cards: [] }],
      [
        {
          id: 's1',
          title: 'old',
          turns: 1,
          model: 'test',
          date: 'today',
          active: true,
        },
      ],
      2,
      false,
    );
    expect(state.sessions[0].active).toBe(false);
    expect(state.messages[0].text).toContain('Connection reset');
  });

  it('renders the retried reply over the fallback', () => {
    const messages: ChatMessage[] = [{ id: 2, role: 'hachi', text: 'fallback', cards: [] }];
    expect(retriedPromptMessages(messages, 2, 'real reply', 'fallback')[0].text).toBe('real reply');
  });
});

describe('buildTurnKey', () => {
  // BB-12: _id in store.ts resets to 100 on every page load. Since the gateway
  // session UUID is preserved across refreshes (sessionStorage), the key
  // `turn-102` from a prior load would match the new turn and replay the old
  // response instantly. The nonce breaks this collision.
  it('produces different keys for the same hachiMsgId with different page-load nonces', () => {
    const key1 = buildTurnKey('aaaa', 102);
    const key2 = buildTurnKey('bbbb', 102);
    expect(key1).not.toBe(key2);
  });

  it('produces the same key for the same nonce and id (retry behavior preserved)', () => {
    expect(buildTurnKey('aaaa', 102)).toBe(buildTurnKey('aaaa', 102));
  });
});

describe('file attachments in chat history', () => {
  it('replays the prompt and chips in upload order, leaving the answer alone', () => {
    const prompt = 'Summarize this.\n\nKeep it short.';
    const body = '[Attached file: report [2].pdf]\nFirst page\n\nSecond page';
    const image = '[Attached image: a.png]\n(Use the view_image tool with path: /tmp/a)';
    const { messages } = reconstructMessagesFromEvents([
      {
        event_type: 'session.turn.started',
        sequence: 1,
        payload: { user_text: [prompt, body, image, '[Attached file: b.txt]\nNotes'].join('\n\n') },
      },
      { event_type: 'text.stream.delta', sequence: 2, payload: { text: body } },
    ]);

    expect(messages[0]).toMatchObject({
      text: prompt,
      attachments: [{ name: 'report [2].pdf' }, { name: 'a.png' }, { name: 'b.txt' }],
    });
    expect(messages[1].text).toBe(body);
  });

  it('handles a file whose extracted text starts with a blank line', () => {
    const result = extractInjectedAttachments('Read this.\n\n[Attached file: a.txt]\n\nFirst line');
    expect(result).toEqual({ text: 'Read this.', attachments: [{ name: 'a.txt' }] });
  });

  it('keeps filenames when the text is pending or unavailable', () => {
    // prose: off (gateway status fixtures)
    const result = extractInjectedAttachments(
      'Read both.\n\n[Attached file: first.pdf \u2014 extraction pending]' +
        '\n\n[Attached file: my (draft).txt (text/plain)] \u2014 no extracted text yet',
    );
    // prose: on
    expect(result).toEqual({
      text: 'Read both.',
      attachments: [{ name: 'first.pdf' }, { name: 'my (draft).txt' }],
    });
  });

  it('keeps inline examples and incomplete file headers in the prompt', () => {
    const prompt = 'I see [Attached file: a.txt]\nthen text.\n\n[Attached file: b.txt]';
    expect(extractInjectedAttachments(prompt)).toEqual({ text: prompt, attachments: [] });
  });
});
