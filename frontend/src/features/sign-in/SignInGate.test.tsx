import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const NOT_SIGNED_IN = { code: 'unauthorized', message: 'Missing or invalid bearer token' };

/** A gateway that accepts only `good-token`, as `hachi serve` does. */
function gateway(_url: string, init?: RequestInit): Promise<Response> {
  const isKnown = new Headers(init?.headers).get('Authorization') === 'Bearer good-token';
  return Promise.resolve(
    isKnown
      ? new Response('[]', { status: 200 })
      : new Response(JSON.stringify(NOT_SIGNED_IN), { status: 401 }),
  );
}

const onSignedIn = vi.fn();

let client: typeof import('../../lib/data/client');
let SignInGate: typeof import('./SignInGate').SignInGate;

function show() {
  render(
    <SignInGate onSignedIn={onSignedIn}>
      <p>Welcome. Hachi is ready</p>
    </SignInGate>,
  );
}

/** Put `text` in the field and press the button. */
function submit(text: string) {
  fireEvent.change(screen.getByLabelText(/Gateway token/), { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
}

async function answer(call: Promise<unknown>) {
  await act(async () => {
    await call.catch(() => undefined);
  });
}

beforeEach(async () => {
  vi.stubGlobal('fetch', vi.fn(gateway));
  // Whether the gateway lets the page in belongs to the page load, so each test gets its own.
  vi.resetModules();
  client = await import('../../lib/data/client');
  ({ SignInGate } = await import('./SignInGate'));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  onSignedIn.mockReset();
});

describe('A page without a valid token (BB-449)', () => {
  it('claims nothing before the gateway has answered', () => {
    show();

    expect(screen.queryByText(/ready/)).toBeNull();
    expect(screen.getByRole('status').textContent).toMatch(/Connecting/);
  });

  it.each(['/health', '/status'])('learns nothing from %s, which anyone may read', async (path) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 200 })));
    show();
    await answer(client.apiGet(path));

    expect(screen.getByRole('status').textContent).toMatch(/Connecting/);
  });

  it('says that it is not signed in, and where the token is', async () => {
    show();
    await answer(client.apiGet('/sessions'));

    expect(screen.getByRole('heading', { name: 'Sign in to the gateway' })).toBeTruthy();
    expect(screen.queryByText(/ready/)).toBeNull();
    expect(screen.getByText('~/.hachi/gateway-token')).toBeTruthy();
    expect(screen.getByText('hachi serve --open')).toBeTruthy();
    expect(screen.getByText(/prints the full path, as "Token file"/)).toBeTruthy();
  });

  it.each([
    ['the token', 'good-token'],
    ['the token with spaces around it', '  good-token\n'],
    ['the whole link', 'http://127.0.0.1:8787/#token=good-token'],
  ])('signs in with %s', async (_what, pasted) => {
    show();
    await answer(client.apiGet('/sessions'));

    submit(pasted);

    await waitFor(() => expect(onSignedIn).toHaveBeenCalledOnce());
    expect(client.authHeaders()).toEqual({ Authorization: 'Bearer good-token' });
    expect(localStorage.length).toBe(0);
  });

  it.each([
    ['a wrong token', 'bad-token', /doesn't accept/],
    ['text that no token can hold', 'das Schlüsselwort', /doesn't accept/],
  ])('refuses %s and keeps nothing', async (_what, pasted, message) => {
    show();
    await answer(client.apiGet('/sessions'));

    submit(pasted);

    expect((await screen.findByRole('alert')).textContent).toMatch(message);
    expect(sessionStorage.length).toBe(0);
    expect(onSignedIn).not.toHaveBeenCalled();
  });

  it('has nothing to send before a token is pasted', async () => {
    show();
    await answer(client.apiGet('/sessions'));

    submit(' ');

    expect(screen.getByRole('button', { name: 'Sign in' })).toHaveProperty('disabled', true);
    expect(sessionStorage.length).toBe(0);
    expect(onSignedIn).not.toHaveBeenCalled();
  });

  it('says so when the gateway does not answer', async () => {
    show();
    await answer(client.apiGet('/sessions'));
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));

    submit('good-token');

    expect((await screen.findByRole('alert')).textContent).toMatch(/doesn't answer/);
  });
});

describe('A page that is signed in', () => {
  it('shows the app after the first answer', async () => {
    sessionStorage.setItem('hachi.gatewayToken', 'good-token');

    show();
    await answer(client.apiGet('/sessions'));

    expect(screen.getByText('Welcome. Hachi is ready')).toBeTruthy();
  });

  it('shows the app when the gateway is away, so the banner can say that', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    show();
    await answer(client.apiGet('/sessions'));

    expect(screen.getByText('Welcome. Hachi is ready')).toBeTruthy();
  });

  it("does not take the model provider's 401 for its own", async () => {
    // The gateway passes on a refused API key with status 401 and another code.
    const refused = { code: 'provider_error', message: 'The model provider refused the API key' };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(JSON.stringify(refused), { status: 401 })),
    );
    show();
    await answer(client.apiGet('/sessions'));

    expect(screen.getByText('Welcome. Hachi is ready')).toBeTruthy();
  });

  it('asks for the token again when the gateway stops accepting it', async () => {
    sessionStorage.setItem('hachi.gatewayToken', 'good-token');
    show();
    await answer(client.apiGet('/sessions'));
    expect(screen.getByText('Welcome. Hachi is ready')).toBeTruthy();

    sessionStorage.setItem('hachi.gatewayToken', 'old-token');
    await answer(client.apiGet('/sessions'));

    expect(screen.getByLabelText(/Gateway token/)).toBeTruthy();
  });
});
