// Tests for the token hand-off that makes the bundled web UI work under `hachi serve`.
// The CLI opens the page at `#token=<token>`; the client stores that token for the tab,
// removes the fragment from the address bar, and sends the bearer header on every call.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  apiGet,
  authHeaders,
  captureTokenFromUrlHash,
  registerReconnectCallback,
  watchTokenFromUrlHash,
} from './client';

const TOKEN_FRAGMENT = '#token=tab-token';

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
});

afterEach(() => {
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe('captureTokenFromUrlHash', () => {
  it('stores the token and sends it as a bearer header', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);

    captureTokenFromUrlHash();

    expect(sessionStorage.length).toBe(1);
    expect(authHeaders()).toEqual({ Authorization: 'Bearer tab-token' });
  });

  it('removes the fragment and keeps the path and query string', () => {
    window.history.replaceState(null, '', `/conversation?session=abc${TOKEN_FRAGMENT}`);

    captureTokenFromUrlHash();

    expect(window.location.pathname).toBe('/conversation');
    expect(window.location.search).toBe('?session=abc');
    expect(window.location.hash).toBe('');
    expect(window.location.href).not.toContain('tab-token');
  });

  it('keeps the token after the fragment is gone', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();

    // A refresh of the same tab has no fragment, so the token must come from storage.
    window.history.replaceState(null, '', '/');
    captureTokenFromUrlHash();

    expect(authHeaders()).toEqual({ Authorization: 'Bearer tab-token' });
  });

  it('captures nothing when the fragment holds no token', () => {
    window.history.replaceState(null, '', '/#section');

    captureTokenFromUrlHash();

    expect(sessionStorage.length).toBe(0);
    expect(window.location.hash).toBe('#section');
  });

  it('leaves an explicit Authorization header alone', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();

    expect(authHeaders({ Authorization: 'Bearer other' })).toEqual({
      Authorization: 'Bearer other',
    });
  });

  it('captures a token that arrives after startup', () => {
    const stop = watchTokenFromUrlHash();
    try {
      window.history.replaceState(null, '', '/#token=late-token');
      window.dispatchEvent(new HashChangeEvent('hashchange'));

      expect(authHeaders()).toEqual({ Authorization: 'Bearer late-token' });
    } finally {
      stop();
    }
  });
});

describe('API requests', () => {
  it('carry the captured token in the Authorization header', async () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await apiGet('/config');

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/config',
      expect.objectContaining({ headers: { Authorization: 'Bearer tab-token' } }),
    );
  });

  it('fall back to the build-time token when the page holds none', async () => {
    vi.stubEnv('VITE_HACHI_TOKEN', 'build-token');
    vi.resetModules();

    const client = await import('./client');

    expect(client.authHeaders()).toEqual({ Authorization: 'Bearer build-token' });
  });
});

describe('connection state', () => {
  async function reconnectingAfter(response: Response): Promise<boolean | undefined> {
    const flag = vi.fn<(reconnecting: boolean) => void>();
    registerReconnectCallback(flag);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => response),
    );

    await apiGet('/config').catch(() => undefined);

    return flag.mock.lastCall?.[0];
  }

  it.each([502, 503, 504])('reports the gateway as unreachable on a proxy %i', async (status) => {
    // A reverse proxy answers with these when the gateway behind it is down (BB-263).
    expect(await reconnectingAfter(new Response('', { status }))).toBe(true);
  });

  it.each([
    [500, 'internal'],
    [503, 'provider_unavailable'],
  ])(
    'reports the gateway as reachable when it answers %i with its own error',
    async (status, code) => {
      const body = JSON.stringify({ code, message: 'boom' });

      expect(await reconnectingAfter(new Response(body, { status }))).toBe(false);
    },
  );

  it('reports the gateway as reachable on success', async () => {
    expect(await reconnectingAfter(new Response('{"ok":true}', { status: 200 }))).toBe(false);
  });
});

describe('gateway sign-in state', () => {
  it('flags a gateway 401 and notifies subscribers', async () => {
    vi.resetModules();
    const client = await import('./client');
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({ code: 'unauthorized', message: 'Missing or invalid bearer token' }),
            { status: 401 },
          ),
      ),
    );
    const seen: boolean[] = [];
    const stop = client.subscribeAuthRequired(() => seen.push(client.isAuthRequired()));

    await expect(client.apiGet('/config')).rejects.toMatchObject({
      status: 401,
      code: 'unauthorized',
    });

    expect(client.isAuthRequired()).toBe(true);
    expect(seen).toEqual([true]);
    stop();
  });

  it('does not flag a provider 401 as a gateway sign-in', async () => {
    vi.resetModules();
    const client = await import('./client');
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(JSON.stringify({ code: 'provider_error', message: 'Invalid API key' }), {
            status: 401,
          }),
      ),
    );

    await expect(client.apiGet('/config')).rejects.toMatchObject({
      status: 401,
      code: 'provider_error',
    });

    expect(client.isAuthRequired()).toBe(false);
  });
});
