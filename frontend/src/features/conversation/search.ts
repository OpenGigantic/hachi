// Home's search params. Kept apart from Conversation.tsx, which reads them through the
// route, so the route's types don't depend on the page that uses them.

/** `?session=<id>` shows a past session's transcript. */
export interface ConversationSearch {
  session?: string;
}

export function validateConversationSearch(search: Record<string, unknown>): ConversationSearch {
  return { session: typeof search.session === 'string' ? search.session : undefined };
}
