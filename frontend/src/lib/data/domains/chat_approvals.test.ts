import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { allowLeashLive, denyLeashLive, startTaskLive } from './chat';
import { useStore } from '../../store/store';

const mine = {
  request_id: 'req-mine',
  operation: 'execute',
  tool: 'run_terminal_command',
  target: 'touch note',
  reason: "'touch' is not in your allowed commands.",
};
const other = { ...mine, request_id: 'req-other', target: 'touch other' };

/** A gateway with two waiting requests. The stream announces the second one. */
function fakeGateway() {
  const decisions: Array<[string, string]> = [];
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  const emit = (event_type: string, payload: unknown) =>
    stream.enqueue(
      new TextEncoder().encode(
        `event: ${event_type}\ndata: ${JSON.stringify({ event_type, payload })}\n\n`,
      ),
    );
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });

  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const decided = /\/approvals\/([^/?]+)$/.exec(url);
    if (decided) {
      decisions.push([decided[1], JSON.parse(String(init?.body)).action]);
      return Promise.resolve(json({ resolved: true }));
    }
    if (url.includes('/stream')) {
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => {
          stream = controller;
          emit('permission.requested', mine);
        },
      });
      return Promise.resolve(new Response(body));
    }
    if (url.endsWith('/messages')) return new Promise<Response>(() => {});
    if (url.endsWith('/approvals')) return Promise.resolve(json({ pending: [other, mine] }));
    if (url.endsWith('/sessions')) return Promise.resolve(json({ session_id: 's1' }));
    return Promise.resolve(json([]));
  });
  return { decisions, emit };
}

describe('the approval request in a live chat (BB-1346)', () => {
  beforeEach(() => {
    useStore.setState({ dataMode: 'live', inContext: null, approvals: [] });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows what is asked, and allows that request instead of the first one', async () => {
    const { decisions } = fakeGateway();
    void startTaskLive('do it', 1);

    await vi.waitFor(() => expect(useStore.getState().inContext).not.toBeNull());
    expect(useStore.getState().inContext).toMatchObject({
      action: 'run_terminal_command → touch note',
      why: mine.reason,
    });
    await vi.waitFor(() => expect(useStore.getState().approvals).toHaveLength(2));
    await allowLeashLive();

    expect(decisions).toEqual([['req-mine', 'allow_once']]);
  });

  it('keeps the request allowed for the session with "Always allow"', async () => {
    const { decisions } = fakeGateway();
    void startTaskLive('do it', 4);

    await vi.waitFor(() => expect(useStore.getState().inContext).not.toBeNull());
    useStore.getState().icAlwaysAllow();

    await vi.waitFor(() => expect(decisions).toEqual([['req-mine', 'approve']]));
  });

  it('does the same from the run screen', async () => {
    const { decisions } = fakeGateway();
    void startTaskLive('do it', 5);

    await vi.waitFor(() => expect(useStore.getState().inContext).not.toBeNull());
    useStore.getState().runAlwaysAllow();

    await vi.waitFor(() => expect(decisions).toEqual([['req-mine', 'approve']]));
  });

  it('denies that request', async () => {
    const { decisions } = fakeGateway();
    void startTaskLive('do it', 2);

    await vi.waitFor(() => expect(useStore.getState().inContext).not.toBeNull());
    await denyLeashLive();

    expect(decisions).toEqual([['req-mine', 'deny']]);
  });

  it('closes the request once it is decided elsewhere or times out', async () => {
    const { emit } = fakeGateway();
    void startTaskLive('do it', 3);
    await vi.waitFor(() => expect(useStore.getState().inContext).not.toBeNull());

    emit('permission.decided', { ...other, decision: 'deny' });
    emit('permission.decided', { ...mine, decision: 'deny' });

    await vi.waitFor(() => expect(useStore.getState().inContext).toBeNull());
  });
});
