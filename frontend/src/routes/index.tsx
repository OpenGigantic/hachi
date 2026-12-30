// Home: /. The conversation from features/conversation, with the activity panel from
// features/activity beside it. On a phone the panel opens as a sheet over the screen.
// The optional `?session=<id>` search param shows a past session's transcript.

import { useState } from 'react';
import { createFileRoute } from '@tanstack/react-router';
import { ActivityButton } from '../features/activity/ActivityButton';
import { ActivityPanel } from '../features/activity/ActivityPanel';
import { ActivitySheet } from '../features/activity/ActivitySheet';
import { ActivityToggle } from '../features/activity/ActivityToggle';
import { ACTIVITY_PANEL_ID, useActivityPanel } from '../features/activity/useActivityPanel';
import { allowAlways, approve, decline } from '../features/approvals/data';
import { Conversation } from '../features/conversation/Conversation';
import { validateConversationSearch } from '../features/conversation/search';
import { useIsMobile } from '../lib/hooks/useMediaQuery';
import { usePresence } from '../lib/hooks/usePresence';
import { SLIDE_MS } from '../lib/ui/motion';

const DECISIONS = {
  onAllowOnce: (id: number) => void approve(id),
  onAlwaysAllow: (id: number) => void allowAlways(id),
  onDecline: (id: number) => void decline(id),
};

function HomeRoute() {
  const activity = useActivityPanel();
  const isMobile = useIsMobile();
  const [sheetOpen, setSheetOpen] = useState(false);
  // The sheet belongs to the phone layout; a wider window shows the card instead.
  const isSheetShown = isMobile && sheetOpen;
  // The card stays on the page while it slides away.
  const card = usePresence(!isMobile && activity.open, SLIDE_MS);

  return (
    <>
      <Conversation
        headerActions={
          isMobile ? (
            <ActivityButton
              open={isSheetShown}
              onOpen={() => setSheetOpen(true)}
              controls={ACTIVITY_PANEL_ID}
            />
          ) : (
            <ActivityToggle
              open={activity.open}
              onToggle={activity.toggle}
              controls={ACTIVITY_PANEL_ID}
            />
          )
        }
        aside={card.isPresent ? <ActivityPanel id={ACTIVITY_PANEL_ID} {...DECISIONS} /> : null}
        isAsideShown={card.isShown}
      />
      {isMobile && (
        <ActivitySheet
          id={ACTIVITY_PANEL_ID}
          isOpen={isSheetShown}
          onClose={() => setSheetOpen(false)}
          {...DECISIONS}
        />
      )}
    </>
  );
}

export const Route = createFileRoute('/')({
  validateSearch: validateConversationSearch,
  component: HomeRoute,
});
