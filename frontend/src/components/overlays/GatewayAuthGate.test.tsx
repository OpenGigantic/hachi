import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const authState = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  let required = false;
  return {
    isRequired: () => required,
    setRequired: (value: boolean) => {
      required = value;
      for (const listener of listeners) listener();
    },
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    reset: () => {
      required = false;
      listeners.clear();
    },
  };
});

const setGatewayToken = vi.hoisted(() => vi.fn());

vi.mock('../../lib/data/client', () => ({
  isAuthRequired: authState.isRequired,
  subscribeAuthRequired: authState.subscribe,
  setGatewayToken,
}));

import { GatewayAuthGate } from './GatewayAuthGate';

beforeEach(() => {
  authState.reset();
  setGatewayToken.mockReset();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('GatewayAuthGate', () => {
  it('renders nothing while the gateway accepts the tab', () => {
    const { container } = render(<GatewayAuthGate />);

    expect(container).toBeEmptyDOMElement();
  });

  it('asks for the token after a gateway 401 and stores it on sign in', () => {
    const onSignedIn = vi.fn();
    render(<GatewayAuthGate onSignedIn={onSignedIn} />);

    act(() => authState.setRequired(true));

    expect(screen.getByRole('heading', { name: 'Sign in to the gateway' })).toBeTruthy();
    expect(screen.getByText(/~\/\.hachi\/gateway-token/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Gateway token/), {
      target: { value: '  pasted-token  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));

    expect(setGatewayToken).toHaveBeenCalledWith('pasted-token');
    expect(onSignedIn).toHaveBeenCalled();
  });

  it('keeps the sign-in button disabled until a token is entered', () => {
    authState.setRequired(true);
    render(<GatewayAuthGate />);

    expect(screen.getByRole('button', { name: 'Sign in' })).toBeDisabled();
  });
});
