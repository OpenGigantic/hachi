// /conversation: the conversation now lives on Home, so this sends old links and
// bookmarks there, keeping a past session's `?session=<id>`.

import { createFileRoute, redirect } from '@tanstack/react-router';
import { validateConversationSearch } from '../features/conversation/search';

export const Route = createFileRoute('/conversation')({
  validateSearch: validateConversationSearch,
  beforeLoad: ({ search }) => {
    throw redirect({ to: '/', search, replace: true });
  },
});
