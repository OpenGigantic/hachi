// What this page knows about its access to the gateway.

import { create } from 'zustand';
import { registerSignInCallback } from '../../lib/data/client';

interface SignInState {
  /** `unknown` until the gateway has answered once. */
  status: 'unknown' | 'open' | 'signed-out';
}

export const useSignIn = create<SignInState>()(() => ({ status: 'unknown' }));

registerSignInCallback((isSignedOut) => {
  useSignIn.setState((state) => {
    // Only a new page load ends this state, so an answer that comes late can't hide the form.
    if (state.status === 'signed-out') return state;
    return { status: isSignedOut ? 'signed-out' : 'open' };
  });
});
