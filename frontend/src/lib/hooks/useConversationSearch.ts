// useConversationSearch: finds past conversations by what was said in them, while you type.

import { useEffect, useState } from 'react';
import { apiGet, USE_MOCKS } from '../data/client';
import type { components } from '../data/schema';

/** Long enough that a word typed at once sends one request. */
const PAUSE_MS = 200;
const MIN_CHARS = 2;

type ConversationSearch = components['schemas']['ConversationSearchResponse'];

/**
 * Search the saved conversations for a text.
 *
 * @returns The matches. There are none until the answer has come, or when none comes.
 */
export function useConversationSearch(query: string): ConversationSearch['results'] {
  const text = query.trim();
  const isAsked = !USE_MOCKS && text.length >= MIN_CHARS;
  const [found, setFound] = useState<{ text: string; matches: ConversationSearch['results'] }>();

  useEffect(() => {
    if (!isAsked) return;
    const request = new AbortController();
    const timer = setTimeout(() => {
      apiGet<ConversationSearch>('/sessions/search', { query: text }, request.signal)
        .then(({ results }) => setFound({ text, matches: results }))
        // The commands still work, and the banner says that the gateway is away.
        .catch(() => undefined);
    }, PAUSE_MS);
    return () => {
      clearTimeout(timer);
      request.abort();
    };
  }, [text, isAsked]);

  return isAsked && found?.text === text ? found.matches : [];
}
