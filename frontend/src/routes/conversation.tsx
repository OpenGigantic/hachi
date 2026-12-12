// Conversation: /conversation. The page lives in features/conversation.
// The optional `?session=<id>` search param shows a past session's transcript.

import { createFileRoute } from '@tanstack/react-router';
import { Conversation } from '../features/conversation/Conversation';

interface ConversationSearch {
  session?: string;
}

function validateConversationSearch(search: Record<string, unknown>): ConversationSearch {
  return {
    session: typeof search.session === 'string' ? search.session : undefined,
  };
}

export const Route = createFileRoute('/conversation')({
  validateSearch: validateConversationSearch,
  component: Conversation,
});
