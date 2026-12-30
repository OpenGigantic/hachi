// /settings opens the first section, or the one that a link such as /settings#spend names.

import { createFileRoute, redirect } from '@tanstack/react-router';

const SECTION_OF_HASH: Record<string, string> = {
  models: '/settings/models',
  permissions: '/settings/permissions',
  spend: '/settings/spending',
  voice: '/settings/voice',
};

export const Route = createFileRoute('/settings/')({
  beforeLoad: ({ location }) => {
    throw redirect({
      to: SECTION_OF_HASH[location.hash] ?? '/settings/general',
      hash: '',
      replace: true,
    });
  },
});
